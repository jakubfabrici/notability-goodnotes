"""The web page's translation table: every language has every string, with the same placeholders."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict

WEB = Path(__file__).resolve().parent.parent / "web"
# deliberately empty: the converter's warnings are in English, so English needs no note
ALLOWED_EMPTY = {("en", "result.warnings.lang")}


def _tables() -> Dict[str, Dict[str, str]]:
    text = (WEB / "i18n.js").read_text(encoding="utf-8")
    body = text[text.index("export const STRINGS = {"):]
    tables: Dict[str, Dict[str, str]] = {}
    lang = None
    for line in body.splitlines():
        start = re.match(r"^  ([a-z]{2}): \{$", line)
        if start:
            lang = start.group(1)
            tables[lang] = {}
            continue
        if line == "  },":
            lang = None
            continue
        entry = re.match(r'^    "([^"]+)": "((?:[^"\\]|\\.)*)",$', line)
        if lang and entry:
            assert entry.group(1) not in tables[lang], f"{lang}: duplicate key {entry.group(1)}"
            tables[lang][entry.group(1)] = entry.group(2)
    return tables


def _declared_langs() -> list:
    text = (WEB / "i18n.js").read_text(encoding="utf-8")
    return re.findall(r'"([a-z]{2})"', re.search(r"export const LANGS = \[([^\]]*)\]", text).group(1))


def test_every_language_has_every_key_with_the_same_placeholders() -> None:
    tables = _tables()
    assert list(tables) == _declared_langs()
    reference = tables["sk"]
    assert len(reference) > 50
    for lang, table in tables.items():
        assert set(table) == set(reference), (lang, set(table) ^ set(reference))
        for key, value in table.items():
            assert value.strip() or (lang, key) in ALLOWED_EMPTY, (lang, key)
            assert set(re.findall(r"\{(\w+)\}", value)) == set(re.findall(r"\{(\w+)\}", reference[key])), (lang, key)


def test_page_and_script_use_only_known_keys() -> None:
    keys = set(_tables()["sk"])
    html = (WEB / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'data-i18n(?:-title|-aria|-placeholder)?="([^"]+)"', html))
    script = (WEB / "app.js").read_text(encoding="utf-8")
    used |= set(re.findall(r'\bt\("([^"]+)"\s*[,)]', script))  # literal keys, not t("stats." + k)
    used |= set(re.findall(r'"(engine\.[a-z]+)"', script))
    assert used and not used - keys, sorted(used - keys)


def test_keys_built_at_run_time_exist() -> None:
    """app.js builds some keys from data: failure codes, item statuses, result counts and the
    plural forms behind tn(); every one must be in the table."""
    keys = set(_tables()["sk"])
    script = (WEB / "app.js").read_text(encoding="utf-8")
    codes = re.findall(r'"([a-z_]+)"', re.search(r"const ITEM_CODES = \[([^\]]*)\]", script).group(1))
    # the codes gnnote.batch.ItemResult documents
    from gnnote import batch

    documented = set(re.findall(r"``([a-z_]+)``", batch.ItemResult.__doc__.split("``code`` says why")[1]))
    assert set(codes) == documented
    wanted = {f"batch.code.{c}" for c in codes} | {"batch.code.unreadable.zip"}
    wanted |= {f"batch.status.{s}" for s in ("converted", "copied", "failed", "skipped")}
    wanted |= {f"batch.count.{c}" for c in ("converted", "copied", "failed", "notProcessed", "skippedFiles")}
    for base in set(re.findall(r'\btn\("([^"]+)"', script)):
        wanted |= {f"{base}.{form}" for form in ("one", "few", "many", "other")}
    assert re.findall(r'\btn\("([^"]+)"', script)
    assert not wanted - keys, sorted(wanted - keys)


def test_plural_forms_use_the_count() -> None:
    for lang, table in _tables().items():
        for key, value in table.items():
            if key.rsplit(".", 1)[-1] in ("one", "few", "many", "other"):
                assert "{n}" in value, (lang, key)


def test_sizes_and_skipped_files_are_shown_in_the_pages_language(tmp_path: Path) -> None:
    """V6-06: formatBytes used toFixed, so the Slovak and Ukrainian pages showed '1.5 MB'; and a
    skipped file without an extension was counted as '?'.  Sizes now go through
    Intl.NumberFormat in the page's language (run in Node when it is installed)."""
    import json
    import shutil
    import subprocess

    import pytest

    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert '(ext || t("batch.skipped.noext"))' in script and '(ext || "?")' not in script
    start, end = script.index("// Numbers in the page's language"), script.index("\nfunction show(")
    assert ".toFixed(" not in script[script.index("function formatBytes("):end]
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    probe = tmp_path / "sizes.js"
    probe.write_text("const MB = 1024 * 1024, GB = 1024 * MB;\nlet lang = 'en';\nconst currentLang = () => lang;\n"
                     + script[start:end] + """
const out = {};
for (const code of ["sk", "en", "uk"]) {
  lang = code;
  out[code] = [formatBytes(512), formatBytes(1536), formatBytes(1.5 * MB), formatBytes(2.5 * GB), formatBytes(-1)];
}
out.supported = Intl.NumberFormat.supportedLocalesOf(["sk", "uk"]);
console.log(JSON.stringify(out));
""", encoding="utf-8")
    proc = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout)
    assert got["en"] == ["512 B", "2 kB", "1.5 MB", "2.50 GB", "?"]
    if got["supported"] != ["sk", "uk"]:
        pytest.skip("this Node.js has no Slovak or Ukrainian number formats (small-icu)")
    assert got["sk"] == ["512 B", "2 kB", "1,5 MB", "2,50 GB", "?"]
    assert got["uk"] == got["sk"]
