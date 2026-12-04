from pathlib import Path

from .observations import read_observations


EXAMPLE_PATH = "example://dimensions"


class VQXLoadObservations:
    """Read image dimension observations from a file in the ComfyUI input directory."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "path": (
                    "STRING",
                    {
                        "default": "vqx-observations.jsonl",
                        "tooltip": "Enter a path relative to the ComfyUI input directory, or example://dimensions for the bundled sample.",
                    },
                ),
            },
        }

    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("report", "observations_jsonl")
    FUNCTION = "load"
    CATEGORY = "VQX"
    DESCRIPTION = "Read Observation/v1 image dimensions and per-image errors from JSONL."

    @classmethod
    def IS_CHANGED(cls, path):
        # The engine can replace this file while the workflow stays the same.
        return float("nan")

    def load(self, path: str) -> tuple[str, str]:
        if path == EXAMPLE_PATH:
            return read_observations(Path(__file__).resolve().parent / "fixtures" / "vqx-observations.jsonl")

        import folder_paths

        relative_path = Path(path)
        if not path.strip() or relative_path.is_absolute():
            raise ValueError("Enter an observation path relative to the ComfyUI input directory.")

        input_dir = Path(folder_paths.get_input_directory()).resolve()
        source = (input_dir / relative_path).resolve()
        if not source.is_relative_to(input_dir):
            raise ValueError("The observation path must stay inside the ComfyUI input directory.")
        if not source.is_file():
            raise ValueError(f"Expected an observation file at {path!r} under the ComfyUI input directory.")
        return read_observations(source)


NODE_CLASS_MAPPINGS = {"VQXLoadObservations": VQXLoadObservations}
NODE_DISPLAY_NAME_MAPPINGS = {"VQXLoadObservations": "VQX Load Observations"}

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
