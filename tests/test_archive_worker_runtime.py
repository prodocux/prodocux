"""Exercise trusted archive runtime selection, including the frozen-host path."""

import os
import shutil
import sys
from pathlib import Path

import pytest
from test_archive_wire import test_archive_wire_lifecycle as run_zip_lifecycle

import prodocux_kernel
from prodocux_kernel.archive_intake.decoders import ArchiveError
from prodocux_kernel.archive_intake.process_guard import qualify_worker_runtime


@pytest.mark.skipif(os.name != "nt", reason="Windows worker runtime")
def test_frozen_host_rejects_missing_or_incomplete_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    for root in (None, "relative-runtime", tmp_path):
        with pytest.raises(ArchiveError, match="PROFILE_UNQUALIFIED"):
            qualify_worker_runtime(root)


@pytest.mark.skipif(
    os.name != "nt" or os.environ.get("PRODOCUX_TEST_APPCONTAINER") != "1",
    reason="requires a Windows AppContainer host",
)
def test_configured_runtime_runs_zip_from_frozen_host_path(tmp_path, monkeypatch):
    source = Path(sys._base_executable).resolve().parent
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    for item in source.glob("*.dll"):
        shutil.copy2(item, runtime)
    shutil.copy2(source / "python.exe", runtime)
    shutil.copytree(source / "DLLs", runtime / "DLLs")
    shutil.copytree(
        source / "Lib",
        runtime / "Lib",
        ignore=shutil.ignore_patterns("site-packages", "__pycache__"),
    )
    site = runtime / "Lib" / "site-packages"
    site.mkdir()
    shutil.copytree(Path(prodocux_kernel.__file__).parent, site / "prodocux_kernel")
    for name in ("rfc8785", "pypdf", "docx", "lxml"):
        module = __import__(name)
        shutil.copytree(Path(module.__file__).parent, site / name)
    import typing_extensions

    shutil.copy2(typing_extensions.__file__, site)
    metadata = site / f"prodocux-{prodocux_kernel.__version__}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        f"Name: prodocux\nVersion: {prodocux_kernel.__version__}\n", encoding="utf-8"
    )

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_base_executable", str(tmp_path / "not-a-worker.exe"))
    monkeypatch.setenv("PRODOCUX_ARCHIVE_WORKER_RUNTIME_ROOT", str(runtime))
    assert qualify_worker_runtime(runtime)[0] == runtime / "python.exe"
    run_zip_lifecycle(tmp_path, monkeypatch, "zip-store-deflate")
