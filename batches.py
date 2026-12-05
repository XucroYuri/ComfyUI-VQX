"""Submit and read durable dimensions jobs using the local VQX engine."""

import errno
import json
import re
from inspect import signature
from pathlib import Path
from tempfile import TemporaryDirectory

from .observations import read_observations


JOB_ID = re.compile(r"sha256:([0-9a-f]{64})")
ARTIFACTS = ("manifest.jsonl", "state.sqlite", "observations.jsonl")


def _engine():
    try:
        from vqx import engine
    except ImportError as exc:
        raise ValueError("Install the VQX engine in the ComfyUI Python environment to use batch nodes.") from exc
    if not hasattr(engine, "batch_status"):
        raise ValueError("Update the VQX engine in the ComfyUI Python environment to use batch nodes.")
    return engine


def _batch_root() -> Path:
    import folder_paths

    root = Path(folder_paths.get_output_directory()).resolve() / "vqx-batches"
    if root.is_symlink():
        raise ValueError("The VQX batch storage directory must not be a symbolic link.")
    return root


def _batch_paths(batch: str) -> tuple[Path, Path, Path]:
    match = JOB_ID.fullmatch(batch)
    if match is None:
        raise ValueError("Enter the complete sha256 batch ID from VQX Submit Batch.")
    folder = _batch_root() / match[1]
    paths = tuple(folder / name for name in ARTIFACTS)
    if folder.is_symlink() or any(path.is_symlink() for path in paths):
        raise ValueError("VQX batch directories and files must not be symbolic links.")
    return paths


def _input_path(name: str, label: str, *, directory: bool = False) -> tuple[Path, Path]:
    import folder_paths

    relative = None if directory else Path(name)
    if not name.strip() or (Path(name) if directory else relative).is_absolute():
        raise ValueError(f"Enter {label} relative to the ComfyUI input directory.")
    root = Path(folder_paths.get_input_directory()).resolve()
    return root, (root / (name if directory else relative)).resolve()


def _submit_directory(engine, directory: str) -> str:
    input_root, images = _input_path(directory, "a directory", directory=True)
    if not images.is_relative_to(input_root) or not images.is_dir():
        raise ValueError("Choose an existing image directory inside the ComfyUI input directory.")
    root = _batch_root()
    root.mkdir(parents=True, exist_ok=True)
    # Both locations have the same parent, so the scanned manifest retains its relative root.
    with TemporaryDirectory(prefix=".scan-", dir=root) as temporary:
        staging = Path(temporary)
        manifest = staging / ARTIFACTS[0]
        if (scan_batch := getattr(engine, "scan_batch", None)) is not None:
            batch = scan_batch(images, manifest)
            _require_manifest(manifest, batch)
            # A restrictive umask can allow writing the manifest but prevent reopening it.
            with manifest.open("rb"):
                pass
        else:
            engine.scan(images, manifest)
            batch = _checked_job(engine, manifest, None)["batch"]
        target = _batch_paths(batch)[0].parent
        try:
            staging.rename(target)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
        return batch


def _require_manifest(manifest: Path, batch: str | None) -> None:
    if not manifest.is_file():
        raise ValueError(f"Batch {batch} was not found. Submit its image directory first.")


def _checked_job(engine, manifest: Path, state: Path | None, batch: str | None = None) -> dict:
    _require_manifest(manifest, batch)
    try:
        job = engine.batch_status(manifest, state)
    except AttributeError as exc:
        if state is None and exc.obj is None and exc.name == "resolve":
            raise ValueError("Update the VQX engine to a version that supports batch identity without a database.") from exc
        raise
    if job.get("schema") != "Job/v1" or job.get("detector") != "dimensions":
        raise ValueError("The VQX engine must provide dimensions Job/v1 responses.")
    if batch is not None and job.get("batch") != batch:
        raise ValueError("The saved manifest or runtime settings differ from this batch ID. Use the original batch or submit again.")
    return job


class _BatchNode:
    CATEGORY = "VQX"

    @classmethod
    def IS_CHANGED(cls, **inputs):
        return float("nan")


class VQXSubmitBatch(_BatchNode):
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"directory": ("STRING", {"default": "vqx-example", "tooltip": "Directory relative to ComfyUI input."})},
            "optional": {"resume_batch": ("STRING", {"default": "", "tooltip": "Enter a saved batch ID to resume it instead of scanning."})},
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("batch",)
    FUNCTION = "run"
    DESCRIPTION = "Run a local CPU dimensions batch. Reuse successful checkpoints when resuming."

    def run(self, directory: str, resume_batch: str = "") -> tuple[str]:
        import folder_paths

        engine = _engine()
        batch = resume_batch.strip() or _submit_directory(engine, directory)
        manifest, state, observations = _batch_paths(batch)
        detect = engine.detect_dimensions
        options = {"state": state, "source_root": Path(folder_paths.get_input_directory())}
        if "expected_batch" in signature(detect).parameters:
            _require_manifest(manifest, batch)
            options["expected_batch"] = batch
        else:
            # Older engines check identity without opening a potentially hot journal.
            _checked_job(engine, manifest, None, batch)
        detect(manifest, observations, **options)
        return (batch,)


class VQXBatchResults(_BatchNode):
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"batch": ("STRING", {"default": "", "tooltip": "Connect or paste a VQX batch ID."})}}

    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("job_status", "report", "observations_jsonl")
    FUNCTION = "load"
    DESCRIPTION = "Read saved batch progress and the latest published observations."

    def load(self, batch: str) -> tuple[str, str, str]:
        batch = batch.strip()
        manifest, state, observations = _batch_paths(batch)
        engine = _engine()
        ready = observations.is_file()
        report, raw = (read_observations(observations) if ready else
                       ("No report published yet. Resume this batch to finish detection.", ""))
        # Read committed progress after the report so it also counts the report's successes.
        job = _checked_job(engine, manifest, state, batch)
        return json.dumps({**job, "report_available": ready}, separators=(",", ":")), report, raw
