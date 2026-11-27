from cil.indexer.indexer import _should_skip_dir


def test_virtualenv_variants_are_skipped():
    for name in (".venv", ".venv-chart", "env-venv", "foo_venv", "site-packages"):
        assert _should_skip_dir(name), name


def test_source_directories_are_kept():
    for name in ("src", "web", "tools", "trading-journal", "server"):
        assert not _should_skip_dir(name), name
