import importlib.util
import json
import os
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from math import isnan
from pathlib import Path, PureWindowsPath
import sys
import tempfile
from threading import Barrier
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


PLUGIN = Path(__file__).resolve().parents[1]
SAMPLE = PLUGIN / "fixtures" / "vqx-observations.jsonl"
SIBLING_SRC = PLUGIN.parent / "VQX(vision_quality_evaluation_engine)" / "src"
JOB = "sha256:" + "ab" * 32
OTHER_JOB = "sha256:" + "cd" * 32


def load_plugin(name="_comfy_vqx_batch_tests"):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / "__init__.py")
    plugin = importlib.util.module_from_spec(spec)
    sys.modules[name] = plugin
    spec.loader.exec_module(plugin)
    return plugin


def snapshot(directory):
    return {
        path.relative_to(directory): (path.stat().st_mtime_ns, path.read_bytes())
        for path in directory.rglob("*") if path.is_file()
    }


class BatchCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.input = self.root / "input"
        self.output = self.root / "output"
        self.images = self.input / "images"
        self.images.mkdir(parents=True)
        self.output.mkdir()
        folders = ModuleType("folder_paths")
        folders.get_input_directory = lambda: str(self.input)
        folders.get_output_directory = lambda: str(self.output)
        self.enterContext(patch.dict(sys.modules, {"folder_paths": folders, "numpy": None, "onnxruntime": None}))

    def job_dir(self, batch):
        return self.output / "vqx-batches" / batch.removeprefix("sha256:")

    def symlink(self, link, target):
        try:
            link.symlink_to(target, target_is_directory=target.is_dir())
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"symbolic links unavailable: {exc}")


class BatchNodeTests(BatchCase):
    def setUp(self):
        super().setUp()
        package = ModuleType("vqx")
        self.engine = package.engine = Mock(spec_set=["scan", "batch_status", "detect_dimensions"])
        self.enterContext(patch.dict(sys.modules, {"vqx": package, "vqx.engine": self.engine}))
        nodes = load_plugin().NODE_CLASS_MAPPINGS
        self.submit = nodes["VQXSubmitBatch"]
        self.results = nodes["VQXBatchResults"]
        self.progress = {
            "schema": "Job/v1", "detector": "dimensions", "batch": JOB,
            "total": 2, "ok": 1, "pending": 1, "status": "pending",
        }
        self.engine.batch_status.side_effect = lambda manifest, state: dict(self.progress)

    def sample_manifest(self, path, *, sort_keys=False):
        root = Path(os.path.relpath(self.images, path.parent)).as_posix()
        rows = []
        for line in SAMPLE.read_bytes().splitlines():
            observation = json.loads(line)
            row = {"schema": "Manifest/v1", "root": root, "asset": observation["asset"], "sources": observation["sources"]}
            rows.append(json.dumps(row, sort_keys=sort_keys))
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    def seed_job(self):
        folder = self.job_dir(JOB)
        folder.mkdir(parents=True)
        self.sample_manifest(folder / "manifest.jsonl")
        return folder

    def test_equivalent_scans_preserve_the_first_manifest(self):
        def scan(directory, output):
            self.assertEqual(directory.resolve(), self.images)
            # Reordering object keys leaves the engine's batch identity intact.
            self.sample_manifest(output, sort_keys=self.engine.scan.call_count > 1)
            return 2, 3

        def detect(manifest, output, *, state, **options):
            folder = self.job_dir(JOB)
            self.assertEqual(manifest, folder / "manifest.jsonl")
            self.assertEqual(state, folder / "state.sqlite")
            self.assertEqual(output, folder / "observations.jsonl")
            state.touch()
            output.write_bytes(SAMPLE.read_bytes())
            return 1, 1

        self.engine.scan.side_effect = scan
        self.engine.detect_dimensions.side_effect = detect
        self.assertEqual(self.submit().run("images"), (JOB,))
        manifest = self.job_dir(JOB) / "manifest.jsonl"
        before = manifest.stat().st_mtime_ns, manifest.read_bytes()
        self.assertEqual(self.submit().run("images"), (JOB,))
        self.assertEqual((manifest.stat().st_mtime_ns, manifest.read_bytes()), before)
        self.assertEqual(self.engine.scan.call_count, 2)
        status, report, raw = self.results().load(JOB)
        self.assertEqual(json.loads(status), {**self.progress, "report_available": True})
        self.assertIn("ok=1 | error=1", report)
        self.assertEqual(raw.encode("utf-8"), SAMPLE.read_bytes())

    def test_results_without_a_published_report_are_read_only(self):
        folder = self.seed_job()
        before = snapshot(folder)
        for ok in (1, 2):
            self.progress.update(ok=ok, pending=2 - ok, status="complete" if ok == 2 else "pending")
            status, report, raw = self.results().load(JOB)
            parsed = json.loads(status)
            self.assertIs(parsed["report_available"], False)
            self.assertEqual(parsed, {**self.progress, "report_available": False})
            self.assertRegex(report.lower(), r"pending|not yet|resume|await|no report")
            self.assertEqual(raw, "")
        self.assertEqual(snapshot(folder), before)
        self.engine.scan.assert_not_called()
        self.engine.detect_dimensions.assert_not_called()

    def test_status_is_read_after_the_report_snapshot(self):
        folder = self.seed_job()
        (folder / "observations.jsonl").touch()
        reader = sys.modules[self.results.__module__]

        def publish_during_read(path):
            self.assertEqual(path, folder / "observations.jsonl")
            self.progress.update(ok=2, pending=0, status="complete")
            return "new report", "new raw text"

        with patch.object(reader, "read_observations", side_effect=publish_during_read):
            status, report, raw = self.results().load(JOB)
        self.assertEqual(json.loads(status), {**self.progress, "report_available": True})
        self.assertEqual((report, raw), ("new report", "new raw text"))

    def test_bad_report_precedes_status_and_a_repaired_report_can_retry(self):
        folder = self.seed_job()
        published = folder / "observations.jsonl"
        expected = SAMPLE.read_bytes()
        published.write_bytes(expected)
        node = self.results()
        self.assertEqual(node.load(JOB)[2].encode("utf-8"), expected)
        self.engine.batch_status.reset_mock()

        staged = folder / "next.jsonl"
        staged.write_bytes(expected + b"{\n\xff\n")
        staged.replace(published)
        with self.assertRaisesRegex(ValueError, "observations.jsonl, line 3: invalid JSON"):
            node.load(JOB)
        self.engine.batch_status.assert_not_called()

        staged.write_bytes(expected)
        staged.replace(published)
        self.progress.update(ok=2, pending=0, status="complete")
        status, _, raw = node.load(JOB)
        self.assertEqual(json.loads(status), {**self.progress, "report_available": True})
        self.assertEqual(raw.encode("utf-8"), expected)
        self.engine.batch_status.assert_called_once_with(folder / "manifest.jsonl", folder / "state.sqlite")

    def test_rejects_directory_escapes_and_non_directories(self):
        (self.input / "file.png").touch()
        for directory in ("", " \t", str(self.images), "../output", "file.png", "missing", "bad\0name"):
            with self.subTest(directory=directory), self.assertRaises(ValueError):
                self.submit().run(directory)
        self.engine.scan.assert_not_called()

    def test_path_validation_keeps_relative_names_and_node_specific_errors(self):
        loader = load_plugin().VQXLoadObservations()
        report = self.input / " 中文.jsonl "
        report.write_bytes(SAMPLE.read_bytes())
        self.assertEqual(loader.load("images/../ 中文.jsonl ")[1].encode("utf-8"), SAMPLE.read_bytes())
        root = sys.modules["folder_paths"]
        with patch.object(root, "get_input_directory", wraps=root.get_input_directory) as locate:
            for name in ("", " \t", str(report)):
                with self.subTest(name=name):
                    with self.assertRaisesRegex(ValueError, "Enter an observation path relative"):
                        loader.load(name)
                    with self.assertRaisesRegex(ValueError, "Enter a directory relative"):
                        self.submit().run(name)
            locate.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Expected an observation file"):
            loader.load("images")
        with self.assertRaisesRegex(ValueError, "Choose an existing image directory"):
            self.submit().run(report.name)
        self.engine.scan.assert_not_called()

    def test_shared_input_path_preserves_each_windows_path_operand(self):
        class WindowsPath(PureWindowsPath):
            def resolve(self):
                return self

        plugin = load_plugin()
        batches = sys.modules[f"{plugin.__name__}.batches"]
        folder_paths = sys.modules["folder_paths"]
        with patch.object(batches, "Path", WindowsPath):
            for root in ("C:/root", "D:/root", "//server/share/root"):
                with patch.object(folder_paths, "get_input_directory", return_value=root):
                    for text in ("file", "./first/../second", "C:leaf/name\u2003/D:", "D:leaf/C:"):
                        with self.subTest(root=root, path=text):
                            base = WindowsPath(root)
                            self.assertEqual(batches._input_path(text, "a directory", directory=True),
                                             (base, base / text))
                            self.assertEqual(batches._input_path(text, "an observation path"),
                                             (base, base / WindowsPath(text)))

    def test_input_and_job_symlinks_cannot_escape_the_host_directories(self):
        self.symlink(self.input / "linked", self.output)
        with self.assertRaises(ValueError):
            self.submit().run("linked")
        folder = self.job_dir(JOB)
        folder.parent.mkdir()
        self.symlink(folder, self.images)
        (self.images / "manifest.jsonl").touch()
        with self.assertRaises(ValueError):
            self.results().load(JOB)
        with self.assertRaises(ValueError):
            self.submit().run("images", resume_batch=JOB)
        self.engine.scan.assert_not_called()
        self.engine.detect_dimensions.assert_not_called()

    def test_rejects_linked_state_before_recovery(self):
        folder = self.seed_job()
        external = self.root / "external.sqlite"
        external.write_bytes(b"untouched")
        self.symlink(folder / "state.sqlite", external)
        with self.assertRaises(ValueError):
            self.submit().run("images", resume_batch=JOB)
        self.engine.detect_dimensions.assert_not_called()
        self.assertEqual(external.read_bytes(), b"untouched")

    def test_bad_ids_and_unknown_jobs_raise_value_errors(self):
        self.seed_job()
        with self.assertRaisesRegex(ValueError, r"(?i)batch|job|sha256"):
            self.results().load("")
        invalid = (
            JOB[7:], "sha256:" + "AB" * 32, JOB[:-1], JOB + "f", "sha256:" + "g" * 64,
            "../" + JOB[7:], str(self.job_dir(JOB)),
        )
        for operation in (self.results().load, lambda value: self.submit().run("images", resume_batch=value)):
            for batch in invalid:
                with self.subTest(batch=batch), self.assertRaisesRegex(ValueError, r"(?i)batch|job|sha256"):
                    operation(batch)
            with self.assertRaisesRegex(ValueError, r"(?i)submit|not found|unknown|does not exist"):
                operation(OTHER_JOB)
        self.engine.scan.assert_not_called()
        self.engine.detect_dimensions.assert_not_called()
        self.assertFalse(self.job_dir(OTHER_JOB).exists())

    def test_recomputed_identity_must_match_for_read_and_resume(self):
        folder = self.seed_job()
        self.progress["batch"] = OTHER_JOB
        before = snapshot(folder)
        with self.assertRaises(ValueError):
            self.results().load(JOB)
        with self.assertRaises(ValueError):
            self.submit().run("images", resume_batch=JOB)
        self.engine.detect_dimensions.assert_not_called()
        self.assertEqual(snapshot(folder), before)

    def test_missing_engine_leaves_node_registration_and_observation_loader_usable(self):
        self.seed_job()
        with patch.dict(sys.modules, {"vqx": None, "vqx.engine": None}):
            plugin = load_plugin("_comfy_vqx_without_engine")
            nodes = plugin.NODE_CLASS_MAPPINGS
            inputs = {"VQXSubmitBatch": {"directory": "images", "resume_batch": ""},
                      "VQXBatchResults": {"batch": JOB}, "VQXLoadObservations": {"path": "example://dimensions"}}
            for name, values in inputs.items():
                self.assertIn(name, plugin.NODE_DISPLAY_NAME_MAPPINGS)
                self.assertEqual(nodes[name].CATEGORY, "VQX")
                first, second = (nodes[name].IS_CHANGED(**values) for _ in range(2))
                self.assertTrue(isnan(first) and isnan(second))
                self.assertIsNot(first, second)
            loader = nodes["VQXLoadObservations"]()
            self.assertTrue(isnan(loader.IS_CHANGED("example://dimensions")))
            report, raw = loader.load("example://dimensions")
            self.assertIn("ok=1 | error=1", report)
            self.assertEqual(raw.encode("utf-8"), SAMPLE.read_bytes())
            with self.assertRaisesRegex(ValueError, r"(?i)install|pip|python environment"):
                nodes["VQXSubmitBatch"]().run("images")
            with self.assertRaisesRegex(ValueError, r"(?i)install|pip|python environment"):
                nodes["VQXBatchResults"]().load(JOB)


class RealBatchTests(BatchCase):
    def setUp(self):
        super().setUp()
        if importlib.util.find_spec("vqx") is None and (SIBLING_SRC / "vqx" / "engine.py").is_file():
            self.enterContext(patch.object(sys, "path", [str(SIBLING_SRC), *sys.path]))
        if importlib.util.find_spec("vqx") is None or importlib.util.find_spec("PIL") is None:
            self.skipTest("integration requires the VQX engine and Pillow")
        from PIL import Image
        from vqx import engine

        self.engine = engine
        nodes = load_plugin().NODE_CLASS_MAPPINGS
        self.submit = nodes["VQXSubmitBatch"]
        self.results = nodes["VQXBatchResults"]
        self.a = self.images / "a.png"
        self.b = self.images / "b.png"
        Image.new("RGB", (7, 4)).save(self.a)
        Image.new("RGB", (3, 5)).save(self.b)

    def engine_id(self):
        manifest = self.root / "reference.jsonl"
        self.engine.scan(self.images, manifest)
        return self.engine.batch_status(manifest, self.root / "absent.sqlite")["batch"]

    def test_generated_jobs_match_engine_identity_and_remain_visible(self):
        first = self.engine_id()
        self.assertRegex(first, r"\Asha256:[0-9a-f]{64}\Z")
        self.assertEqual(self.submit().run("images"), (first,))
        self.assertEqual(self.submit().run("images"), (first,))
        self.b.unlink()
        second, = self.submit().run("images")
        self.assertNotEqual(second, first)
        results = load_plugin("_comfy_vqx_reopened").NODE_CLASS_MAPPINGS["VQXBatchResults"]
        for batch, total in ((second, 1), (first, 2)):
            with self.subTest(batch=batch):
                folder = self.job_dir(batch)
                self.assertTrue((folder / "state.sqlite").is_file())
                expected = self.engine.batch_status(folder / "manifest.jsonl", folder / "state.sqlite")
                status, report, raw = results().load(batch)
                job = json.loads(status)
                self.assertEqual(job, {**expected, "report_available": True})
                self.assertEqual((job["batch"], job["ok"], job["total"]), (batch, total, total))
                self.assertIs(job["report_available"], True)
                self.assertIn(f"ok={total} | error=0", report)
                self.assertEqual(raw.encode("utf-8"), (folder / "observations.jsonl").read_bytes())

    def test_submit_and_resume_check_the_manifest_once_at_detection(self):
        from vqx import state as state_store

        parse, identify = self.engine._manifest_entries, state_store._batch_key
        with patch.object(self.engine, "_manifest_entries", wraps=parse) as parsed, \
                patch.object(state_store, "_batch_key", wraps=identify) as identified:
            batch, = self.submit().run("images")
            # The scan identifies its own rows. Only detection reopens the installed manifest.
            self.assertEqual((parsed.call_count, identified.call_count), (1, 2))
            self.assertEqual(parsed.call_args.args[0], self.job_dir(batch) / "manifest.jsonl")
            parsed.reset_mock()
            identified.reset_mock()
            self.assertEqual(self.submit().run("ignored", resume_batch=batch), (batch,))
            self.assertEqual((parsed.call_count, identified.call_count), (1, 1))
        status, _, _ = self.results().load(batch)
        self.assertEqual(json.loads(status)["ok"], 2)

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "requires POSIX permissions for an unprivileged user")
    def test_unreadable_staged_manifest_does_not_claim_the_batch_directory(self):
        batch = self.engine_id()
        folder = self.job_dir(batch)
        folder.parent.mkdir()
        for fast_scan in (False, True):
            with self.subTest(fast_scan=fast_scan), patch.object(self.engine, "scan_batch", self.engine.scan_batch if fast_scan else None):
                prior = os.umask(0o400)
                try:
                    with self.assertRaises(PermissionError):
                        self.submit().run("images")
                finally:
                    os.umask(prior)
                self.assertEqual(list(folder.parent.iterdir()), [])
        self.assertEqual(self.submit().run("images"), (batch,))

    def test_scans_with_the_same_id_keep_the_first_concurrent_manifest(self):
        scan_batch = self.engine.scan_batch
        arrived = Barrier(2)
        staged_bytes = []

        def stage_with_distinct_serialization(directory, output):
            key = scan_batch(directory, output)
            rows = [json.loads(line) for line in output.read_bytes().splitlines()]
            raw = "".join(json.dumps(dict(row, staging=output.parent.name), sort_keys=True) + "\n" for row in rows).encode()
            output.write_bytes(raw)
            staged_bytes.append(raw)
            arrived.wait(timeout=8)
            return key

        expected = self.engine_id()
        with patch.object(self.engine, "scan_batch", stage_with_distinct_serialization), ThreadPoolExecutor(2) as workers:
            jobs = [workers.submit(self.submit().run, "images") for _ in range(2)]
            self.assertEqual([job.result(timeout=15) for job in jobs], [(expected,), (expected,)])
        folder = self.job_dir(expected)
        saved = (folder / "manifest.jsonl").read_bytes()
        self.assertEqual(len(set(staged_bytes)), 2)
        self.assertIn(saved, staged_bytes)
        self.assertEqual(list(folder.parent.iterdir()), [folder])
        self.assertEqual(self.submit().run("images"), (expected,))
        self.assertEqual((folder / "manifest.jsonl").read_bytes(), saved)
        status, _, _ = self.results().load(expected)
        self.assertEqual(json.loads(status)["ok"], 2)

    def test_detect_rejects_a_manifest_replaced_after_job_selection(self):
        batch = self.engine_id()
        folder = self.job_dir(batch)
        manifest, state, report = (folder / name for name in ("manifest.jsonl", "state.sqlite", "observations.jsonl"))
        detect = self.engine.detect_dimensions

        @wraps(detect)
        def replace_then_detect(selected_manifest, output, **options):
            self.assertEqual(options["expected_batch"], batch)
            entries = selected_manifest.read_bytes().splitlines(keepends=True)
            replacement = self.root / "swapped.jsonl"
            replacement.write_bytes(b"".join(reversed(entries)))
            replacement.replace(selected_manifest)
            return detect(selected_manifest, output, **options)

        with patch.object(self.engine, "detect_dimensions", replace_then_detect):
            with self.assertRaisesRegex(ValueError, "differ from this batch ID"):
                self.submit().run("images")
        self.assertFalse(state.exists())
        self.assertFalse(report.exists())
        manifest.write_bytes(b"".join(reversed(manifest.read_bytes().splitlines(keepends=True))))
        self.assertEqual(self.submit().run("images", resume_batch=batch), (batch,))
        previous = state.read_bytes(), report.read_bytes()
        with patch.object(self.engine, "detect_dimensions", replace_then_detect):
            with self.assertRaisesRegex(ValueError, "differ from this batch ID"):
                self.submit().run("images", resume_batch=batch)
        self.assertEqual((state.read_bytes(), report.read_bytes()), previous)

    def test_explicit_resume_reuses_partial_state_and_committed_manifest(self):
        batch = self.engine_id()
        detect = self.engine.detect_dimensions
        b_data = self.b.read_bytes()

        def stop_before_publication(manifest, output, *, state, **options):
            # Keep the real SQLite checkpoint for a.png and interrupt before publishing the job's report.
            self.b.unlink()
            try:
                counts = detect(manifest, self.root / "unpublished.jsonl", state=state, **options)
                self.assertEqual(counts, (1, 1))
            finally:
                self.b.write_bytes(b_data)
            raise KeyboardInterrupt

        with patch.object(self.engine, "detect_dimensions", side_effect=stop_before_publication):
            with self.assertRaises(KeyboardInterrupt):
                self.submit().run("images")
        folder = self.job_dir(batch)
        manifest = folder / "manifest.jsonl"
        before = snapshot(folder)
        self.assertTrue((folder / "state.sqlite").is_file())
        nodes = load_plugin("_comfy_vqx_restart").NODE_CLASS_MAPPINGS
        status, pending, raw = nodes["VQXBatchResults"]().load(batch)
        job = json.loads(status)
        self.assertEqual((job["ok"], job["pending"]), (1, 1))
        self.assertIs(job["report_available"], False)
        self.assertTrue(pending.strip())
        self.assertEqual(raw, "")
        self.assertEqual(snapshot(folder), before)

        self.a.unlink()
        (self.images / "new.png").write_bytes(b_data)
        with patch.object(self.engine, "scan", side_effect=AssertionError("resumed batch scanned the input")), \
                patch.object(self.engine, "scan_batch", create=True, side_effect=AssertionError("resumed batch scanned the input")):
            self.assertEqual(nodes["VQXSubmitBatch"]().run("images", resume_batch=batch), (batch,))
        self.assertEqual((manifest.stat().st_mtime_ns, manifest.read_bytes()), before[Path("manifest.jsonl")])
        status, report, raw = nodes["VQXBatchResults"]().load(batch)
        job = json.loads(status)
        self.assertEqual((job["batch"], job["ok"], job["pending"]), (batch, 2, 0))
        self.assertIs(job["report_available"], True)
        self.assertIn("ok=2 | error=0", report)
        rows = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual({row["source"]: row["value"] for row in rows}, {
            "a.png": {"width": 7, "height": 4}, "b.png": {"width": 3, "height": 5},
        })
        self.assertEqual(raw.encode("utf-8"), (folder / "observations.jsonl").read_bytes())

    def test_resume_checks_saved_sources_against_the_current_input_boundary(self):
        nested = self.images / "nested"
        nested.mkdir()
        self.a.rename(nested / "a.png")
        with patch.object(self.engine, "detect_dimensions", return_value=(0, 0)):
            batch, = self.submit().run("images")
        outside = self.root / "relocated"
        nested.rename(outside)
        self.symlink(nested, outside)
        folder = self.job_dir(batch)
        before = snapshot(folder)
        with self.assertRaises(ValueError):
            self.submit().run("images", resume_batch=batch)
        self.assertEqual(snapshot(folder), before)

    def test_tampered_manifest_is_rejected_even_on_a_fresh_submission(self):
        batch, = self.submit().run("images")
        folder = self.job_dir(batch)
        manifest = folder / "manifest.jsonl"
        rows = [json.loads(line) for line in manifest.read_bytes().splitlines()]
        rows[0]["sources"] = ["changed.png"]
        manifest.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        self.assertNotEqual(self.engine.batch_status(manifest, folder / "state.sqlite")["batch"], batch)
        before = snapshot(folder)
        operations = {
            "read": lambda: self.results().load(batch),
            "resume": lambda: self.submit().run("images", resume_batch=batch),
            "submit": lambda: self.submit().run("images"),
        }
        for name, operation in operations.items():
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    operation()
                self.assertEqual(snapshot(folder), before)


if __name__ == "__main__":
    unittest.main()
