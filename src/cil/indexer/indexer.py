import hashlib
import logging
import os

from cil.ignore import load_cilignore, matches_ignore_path
from cil.indexer.ast_parser import ASTParser
from cil.indexer.anomaly_detector.dispatcher import AnomalyDetector
from cil.models import CILIndex, FileIndex

MAX_FILE_SIZE = int(os.environ.get("CIL_MAX_FILE_SIZE", 5 * 1024 * 1024))

from pathlib import Path


def _norm(p: str) -> Path:
    """Normalize a user-supplied path: expand ~ and resolve symlinks."""
    return Path(p).expanduser().resolve(strict=False)


PYTHON_EXTENSIONS = {".py", ".pyi"}
EXCLUDED_DIR_NAMES = {
    "__pycache__", ".git", ".venv", "venv", "node_modules",
    ".mypy_cache", ".pytest_cache", "dist", "build", "egg-info",
    "site-packages",
}


def _should_skip_dir(name: str) -> bool:
    """Skip generated/dependency trees that are not project source.

    Exclusion is deliberately broader than an exact `.venv` match: agent
    workspaces commonly use named virtualenvs such as `.venv-chart`, and
    walking their `site-packages` produces huge ASTs that exhaust memory.
    """
    lowered = name.lower()
    return (
        name in EXCLUDED_DIR_NAMES
        or lowered.startswith(".venv-")
        or lowered.endswith("-venv")
        or lowered.endswith("_venv")
    )


SUPPORTED_EXTENSIONS = {
    ".py", ".pyi",   # Python
    ".ts", ".tsx",   # TypeScript
    ".js", ".jsx",   # JavaScript
    ".go",           # Go
    ".rs",           # Rust
    ".java",         # Java
    ".c", ".h",      # C
}


def _file_hash(file_path: str) -> str:
    """Compute SHA-256 hash of a file's contents."""
    h = hashlib.sha256()
    try:
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
    except Exception:
        return ""
    return h.hexdigest()


class Indexer:
    """Index a Python project directory and produce a CILIndex."""

    def __init__(self):
        self.parser = ASTParser()
        self.detector = AnomalyDetector()

    def index_directory(
        self,
        project_path: str,
        enrich: bool = False,
        incremental: bool = False,
        previous_index: CILIndex | None = None,
        ignore_dirs: list[str] | tuple[str, ...] | None = None,
        ignore_files: list[str] | tuple[str, ...] | None = None,
    ) -> CILIndex:
        """Walk the directory, parse all Python files, and build the index.

        Ignore rules come from the project `.cilignore` plus any extra
        directory/file patterns passed by the caller. If incremental=True and
        previous_index is provided, only re-index files whose hash changed.
        """
        project_path = str(_norm(project_path))
        real_project = os.path.realpath(project_path)

        cil_dir_patterns, cil_file_patterns = load_cilignore(project_path)
        dir_ignore_patterns = cil_dir_patterns + list(ignore_dirs or [])
        file_ignore_patterns = cil_file_patterns + list(ignore_files or [])

        # Build previous hash map for incremental mode
        prev_hashes: dict[str, str] = {}
        prev_file_indices: dict[str, FileIndex] = {}
        prev_calls = []
        prev_mutations = []
        prev_anomalies = []
        if incremental and previous_index:
            for fp, fi in previous_index.file_indices.items():
                prev_hashes[fp] = fi.file_hash
                prev_file_indices[fp] = fi
            prev_calls = list(previous_index.call_graph)
            prev_mutations = list(previous_index.mutations)
            prev_anomalies = list(previous_index.anomalies)

        file_indices = {}
        all_calls = []
        all_mutations = []
        all_anomalies = []
        files_skipped = 0
        files_indexed = 0
        ignored_dirs = 0
        ignored_files = 0
        unchanged_files: set[str] = set()

        for root, dirs, files in os.walk(project_path):
            # Skip common non-source directories plus .cilignore/CLI rules.
            kept_dirs = []
            for name in dirs:
                rel_dir = os.path.relpath(os.path.join(root, name), project_path)
                if _should_skip_dir(name) or matches_ignore_path(rel_dir, dir_ignore_patterns):
                    ignored_dirs += 1
                    continue
                kept_dirs.append(name)
            dirs[:] = kept_dirs

            for fname in files:
                ext = os.path.splitext(fname)[1]
                if ext not in SUPPORTED_EXTENSIONS:
                    continue

                file_path = os.path.join(root, fname)
                rel_file = os.path.relpath(file_path, project_path)
                if matches_ignore_path(rel_file, file_ignore_patterns):
                    ignored_files += 1
                    continue
                real_file = os.path.realpath(file_path)
                if not (real_file.startswith(real_project + os.sep) or real_file == real_project):
                    logging.warning(f"Skipping file outside project scope: {file_path}")
                    continue

                # Skip oversized files — prevent memory exhaustion during parsing
                try:
                    file_size = os.path.getsize(file_path)
                    if file_size > MAX_FILE_SIZE:
                        logging.warning(
                            f"Skipping oversized file ({file_size} bytes, limit {MAX_FILE_SIZE}): {file_path}"
                        )
                        continue
                except OSError:
                    pass

                current_hash = _file_hash(file_path)

                # Incremental: skip unchanged files
                if incremental and prev_hashes.get(file_path) == current_hash:
                    file_indices[file_path] = prev_file_indices[file_path]
                    unchanged_files.add(file_path)
                    files_skipped += 1
                    continue

                try:
                    file_index = self.parser.parse_file(file_path)
                    file_index.file_hash = current_hash
                    file_indices[file_path] = file_index
                    all_calls.extend(self.parser.calls)
                    all_mutations.extend(self.parser.mutations)

                    # Run anomaly detection
                    anomalies = self.detector.analyze_file(
                        file_path, file_index.symbols, file_index.imports
                    )
                    all_anomalies.extend(anomalies)

                    # Enrich symbols with risk_flags from anomalies
                    self._enrich_symbols(file_index, anomalies)

                    files_indexed += 1

                except Exception as e:
                    print(f"Warning: failed to parse {file_path}: {e}")

        # In incremental mode, preserve call graph/mutations/anomalies
        # for unchanged files
        if incremental and unchanged_files:
            for c in prev_calls:
                if c.caller.split(":")[0] in unchanged_files:
                    all_calls.append(c)
            for m in prev_mutations:
                if m.source.split(":")[0] in unchanged_files:
                    all_mutations.append(m)
            for a in prev_anomalies:
                if a.file_path in unchanged_files:
                    all_anomalies.append(a)

        # Optional LLM enrichment
        if enrich:
            self._llm_enrich(file_indices, real_project)

        cil_index = CILIndex(
            project_path=project_path,
            file_indices=file_indices,
            call_graph=all_calls,
            mutations=all_mutations,
            anomalies=all_anomalies,
        )

        if incremental:
            print(f"  Incremental: {files_indexed} files indexed, {files_skipped} skipped")
        if ignored_dirs or ignored_files:
            print(f"  Ignore rules: {ignored_dirs} dir(s), {ignored_files} file(s) skipped")

        return cil_index

    def _enrich_symbols(self, file_index: FileIndex, anomalies: list[dict]):
        """Add risk_flags to symbols based on detected anomalies."""
        # Build a map of line -> anomaly types
        line_anomalies = {}
        for a in anomalies:
            line = a["line"]
            if line not in line_anomalies:
                line_anomalies[line] = []
            line_anomalies[line].append(a["type"])

        for sym in file_index.symbols:
            flags = set()
            # Check anomalies at the symbol's start line
            if sym.line_start in line_anomalies:
                flags.update(line_anomalies[sym.line_start])
            # Check anomalies within the symbol's range
            for line in range(sym.line_start, sym.line_end + 1):
                if line in line_anomalies:
                    flags.update(line_anomalies[line])
            sym.risk_flags = sorted(flags)

    def _llm_enrich(self, file_indices: dict[str, FileIndex], real_project: str | None = None):
        """Run LLM enrichment on all symbols.

        If real_project is provided, each file path is resolved and verified
        to stay within project bounds before reading.
        """
        from cil.enricher.enricher import SemanticEnricher

        enricher = SemanticEnricher()
        if not enricher.api_key:
            print("Warning: OPENAI_API_KEY not set, skipping LLM enrichment")
            return

        # Build source lines map
        source_map = {}
        for file_path in file_indices:
            # Defense-in-depth: verify file stays within project scope
            if real_project:
                real_file = os.path.realpath(file_path)
                if not (real_file.startswith(real_project + os.sep) or real_file == real_project):
                    logging.warning(f"Skipping file outside project scope during enrichment: {file_path}")
                    continue
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    source_map[file_path] = f.read()
            except Exception:
                pass

        # Enrich in batches of 10
        batch_size = 10
        for file_path, fi in file_indices.items():
            for i in range(0, len(fi.symbols), batch_size):
                batch = fi.symbols[i:i + batch_size]
                print(f"  Enriching {file_path}:{batch[0].name}+{len(batch)-1}...")
                enriched = enricher.enrich_batch(batch, source_map)
                # Update in place
                for j, sym in enumerate(batch):
                    fi.symbols[i + j] = enriched[j]

