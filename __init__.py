from pathlib import Path

from .batches import VQXBatchResults, VQXSubmitBatch, _BatchNode, _input_path
from .observations import read_observations


EXAMPLE_PATH = "example://dimensions"


class VQXLoadObservations(_BatchNode):
    """Read VQX observations from the ComfyUI input directory."""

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
    DESCRIPTION = "Read Observation/v1 image dimensions, WD tag scores, and per-image errors from JSONL."

    @classmethod
    def IS_CHANGED(cls, path):
        return super().IS_CHANGED(path=path)

    def load(self, path: str) -> tuple[str, str]:
        if path == EXAMPLE_PATH:
            return read_observations(Path(__file__).resolve().parent / "fixtures" / "vqx-observations.jsonl")

        input_dir, source = _input_path(path, "an observation path")
        if not source.is_relative_to(input_dir):
            raise ValueError("The observation path must stay inside the ComfyUI input directory.")
        if not source.is_file():
            raise ValueError(f"Expected an observation file at {path!r} under the ComfyUI input directory.")
        return read_observations(source)


NODE_CLASS_MAPPINGS = {
    "VQXLoadObservations": VQXLoadObservations,
    "VQXSubmitBatch": VQXSubmitBatch,
    "VQXBatchResults": VQXBatchResults,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "VQXLoadObservations": "VQX Load Observations",
    "VQXSubmitBatch": "VQX Submit Batch",
    "VQXBatchResults": "VQX Batch Results",
}
