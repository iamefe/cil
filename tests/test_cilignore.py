from cil.ignore import load_cilignore, matches_ignore_path
from cil.indexer import Indexer


def test_load_cilignore_splits_dir_and_file_patterns(tmp_path):
    (tmp_path / ".cilignore").write_text(
        "# comment\n\ngenerated/\ntools/.venv-chart/\n*.log\nsecrets/key.py\n"
    )

    dirs, files = load_cilignore(str(tmp_path))

    assert dirs == ["generated", "tools/.venv-chart"]
    assert files == ["*.log", "secrets/key.py"]


def test_matches_ignore_path_handles_paths_and_globs():
    assert matches_ignore_path("generated/a.py", ["generated"])
    assert matches_ignore_path("tools/.venv-chart/lib/x.py", ["tools/.venv-chart"])
    assert matches_ignore_path("logs/run.log", ["*.log"])
    assert not matches_ignore_path("src/main.py", ["generated", "*.log"])


def test_indexer_honors_cilignore(tmp_path):
    (tmp_path / "keep.py").write_text("def kept():\n    return 1\n")
    (tmp_path / "skip.py").write_text("def skipped():\n    return 2\n")
    generated = tmp_path / "generated"
    generated.mkdir()
    (generated / "bad.py").write_text("def bad():\n    return 3\n")
    (tmp_path / ".cilignore").write_text("generated/\nskip.py\n")

    index = Indexer().index_directory(str(tmp_path))

    paths = set(index.file_indices)
    assert str(tmp_path / "keep.py") in paths
    assert str(tmp_path / "skip.py") not in paths
    assert str(generated / "bad.py") not in paths


def test_indexer_honors_extra_ignore_patterns(tmp_path):
    (tmp_path / "keep.py").write_text("def kept():\n    return 1\n")
    (tmp_path / "skip.py").write_text("def skipped():\n    return 2\n")
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "bad.py").write_text("def bad():\n    return 3\n")

    index = Indexer().index_directory(
        str(tmp_path), ignore_dirs=["extra"], ignore_files=["skip.py"]
    )

    paths = set(index.file_indices)
    assert str(tmp_path / "keep.py") in paths
    assert str(tmp_path / "skip.py") not in paths
    assert str(extra / "bad.py") not in paths


def test_matches_ignore_path_preserves_leading_dots():
    assert matches_ignore_path(".env.local", [".env.local"])
    assert matches_ignore_path(".hidden/secret.py", [".hidden"])
    assert not matches_ignore_path("env.local", [".env.local"])
