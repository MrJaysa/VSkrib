import argparse
import os
import demucs.api

OUTPUT_DIR = "output_stems"


def split_audio(file_path):
    separator = demucs.api.Separator(model="htdemucs")

    print(f"Separating {file_path}...")
    _, stems = separator.separate_audio_file(file_path)

    foreground = stems["vocals"]
    background = stems["drums"] + stems["bass"] + stems["other"]

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    demucs.api.save_audio(
        foreground,
        os.path.join(OUTPUT_DIR, "foreground.wav"),
        samplerate=separator.samplerate,
    )
    demucs.api.save_audio(
        background,
        os.path.join(OUTPUT_DIR, "background.wav"),
        samplerate=separator.samplerate,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("input_file", nargs="?", default="audios/test_audio.mp3")
    args = parser.parse_args()

    if os.path.exists(args.input_file):
        split_audio(args.input_file)
        print("Done!")
    else:
        print(f"Missing input audio file: {args.input_file}")
