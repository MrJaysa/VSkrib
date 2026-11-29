const form = document.getElementById("upload-form");
const audioInput = document.getElementById("audio-input");
const submitBtn = document.getElementById("submit-btn");
const statusBox = document.getElementById("status-box");
const statusText = document.getElementById("status-text");
const progressBar = document.getElementById("progress-bar");
const resultBox = document.getElementById("result-box");
const errorText = document.getElementById("error-text");

const censoredPlayer = document.getElementById("censored-player");
const vocalsPlayer = document.getElementById("vocals-player");
const backgroundPlayer = document.getElementById("background-player");
const flaggedNote = document.getElementById("flagged-note");
const cueList = document.getElementById("cue-list");
const noSpeech = document.getElementById("no-speech");
const wordTable = document.getElementById("word-table");
const srtDownload = document.getElementById("srt-download");
const jsonDownload = document.getElementById("json-download");

const STATUS_LABELS = {
  queued: "Queued…",
  separating: "Separating vocals from background…",
  transcribing: "Transcribing vocals…",
  censoring: "Censoring and mixing…",
};

const socket = io();
let currentJobId = null;
let cueItems = [];

socket.on("connect", () => {
  if (currentJobId) socket.emit("subscribe", { job_id: currentJobId });
});

socket.on("disconnect", () => {
  if (currentJobId) statusText.textContent = "Connection lost, reconnecting…";
});

socket.on("job_update", (job) => {
  if (job.job_id !== currentJobId) return;

  if (job.status === "done") {
    currentJobId = null;
    showResult(job);
  } else if (job.status === "error") {
    currentJobId = null;
    showError(job.error || "Processing failed");
  } else {
    updateProgress(job);
  }
});

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  resetUI();

  const file = audioInput.files[0];
  if (!file) return;

  const formData = new FormData();
  formData.append("file", file);

  submitBtn.disabled = true;
  statusBox.classList.remove("hidden");
  statusText.textContent = "Uploading…";

  try {
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload failed");

    currentJobId = data.job_id;
    socket.emit("subscribe", { job_id: currentJobId });
  } catch (err) {
    showError(err.message);
  }
});

function updateProgress(job) {
  const percent = Math.round(job.progress || 0);
  progressBar.style.width = `${percent}%`;
  statusText.textContent = `${STATUS_LABELS[job.status] || "Processing…"} ${percent}%`;
}

function formatTime(seconds) {
  const totalMs = Math.max(0, Math.round(seconds * 1000));
  const ms = String(totalMs % 1000).padStart(3, "0");
  const totalSeconds = Math.floor(totalMs / 1000);
  const secs = String(totalSeconds % 60).padStart(2, "0");
  const totalMinutes = Math.floor(totalSeconds / 60);
  const mins = String(totalMinutes % 60).padStart(2, "0");
  const hours = Math.floor(totalMinutes / 60);
  const base = `${mins}:${secs}.${ms}`;
  return hours ? `${hours}:${base}` : base;
}

function renderCues(cues) {
  cueList.replaceChildren();
  cueItems = [];

  cues.forEach((cue) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className =
      "w-full flex gap-3 px-3 py-2 text-left hover:bg-gray-50 transition";

    const time = document.createElement("span");
    time.className = "shrink-0 font-mono text-xs text-gray-500 pt-0.5";
    time.textContent = `${formatTime(cue.start)} → ${formatTime(cue.end)}`;

    const text = document.createElement("span");
    text.className = "text-gray-800";
    text.textContent = cue.text;

    button.append(time, text);
    button.addEventListener("click", () => {
      censoredPlayer.currentTime = cue.start;
      censoredPlayer.play();
    });

    item.appendChild(button);
    cueList.appendChild(item);
    cueItems.push({ cue, item });
  });

  noSpeech.classList.toggle("hidden", cues.length > 0);
}

function renderWords(words) {
  wordTable.replaceChildren();

  words.forEach((word) => {
    const row = document.createElement("tr");
    if (word.censored) row.className = "bg-red-50";

    [word.word, formatTime(word.start), formatTime(word.end)].forEach(
      (value, i) => {
        const cell = document.createElement("td");
        cell.className = i === 0 ? "px-3 py-1.5" : "px-3 py-1.5 font-mono text-xs";
        cell.textContent = value;
        row.appendChild(cell);
      }
    );
    wordTable.appendChild(row);
  });
}

censoredPlayer.addEventListener("timeupdate", () => {
  const now = censoredPlayer.currentTime;
  cueItems.forEach(({ cue, item }) => {
    item.classList.toggle("bg-indigo-50", now >= cue.start && now < cue.end);
  });
});

function showResult(job) {
  statusBox.classList.add("hidden");
  resultBox.classList.remove("hidden");
  submitBtn.disabled = false;

  censoredPlayer.src = `/output/${job.censored_file}`;
  vocalsPlayer.src = `/output/${job.vocals_file}`;
  backgroundPlayer.src = `/output/${job.background_file}`;

  const count = job.flagged_count || 0;
  flaggedNote.textContent =
    count === 0
      ? "No profanity found."
      : `${count} flagged ${count === 1 ? "word" : "words"} bleeped.`;

  renderCues(job.cues || []);
  renderWords(job.words || []);

  srtDownload.href = `/output/${job.srt_file}`;
  srtDownload.setAttribute("download", job.srt_file);
  jsonDownload.href = `/output/${job.json_file}`;
  jsonDownload.setAttribute("download", job.json_file);
}

function showError(message) {
  statusBox.classList.add("hidden");
  submitBtn.disabled = false;
  errorText.textContent = message;
  errorText.classList.remove("hidden");
}

function resetUI() {
  currentJobId = null;
  statusBox.classList.add("hidden");
  resultBox.classList.add("hidden");
  errorText.classList.add("hidden");
  progressBar.style.width = "0%";
  censoredPlayer.pause();
}