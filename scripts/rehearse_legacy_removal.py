"""Rehearse retiring the legacy classifier DB — DELETE WITH legacy_classifiers.py.

Proves the claim that removal is a delete, not an edit: it strips every
`LEGACY-DB BEGIN`..`LEGACY-DB END` block and every line carrying a bare
`LEGACY-DB` marker, removes the module and its tests, and leaves the suite to
judge the result.

    git checkout -b rehearse && python3 scripts/rehearse_legacy_removal.py \\
        && python3 -m pytest -q && npm run test:js

Expect green, and `grep -rn LEGACY-DB src tests` to come back empty. RUN IT ON
A THROWAWAY BRANCH: it edits the working tree in place.

Earlier versions of the feature failed this four times — a marker on a line
that also held something permanent, a bare `*` left dangling, orphan lines
from a multi-line comment, and a call left with no arguments. Keep it passing
and retirement day stays mechanical.
"""
import pathlib

FILES = [
    "src/routes/htmx.py", "src/services/survey_config.py",
    "src/services/probability.py", "src/services/classifiers.py",
    "src/static/js/helpers.js", "src/templates/index.html.jinja",
    "src/templates/main_table_objects/objects_table.html.jinja",
    "src/templates/object_detail/container.html.jinja",
    "src/templates/search_form/form.html.jinja",
]

for f in FILES:
    p = pathlib.Path(f)
    lines = p.read_text().splitlines(keepends=True)
    out, depth = [], 0
    for ln in lines:
        if "LEGACY-DB BEGIN" in ln:
            depth += 1
            continue
        if "LEGACY-DB END" in ln:
            depth -= 1
            assert depth >= 0, f"{f}: unbalanced END"
            continue
        if depth:
            continue
        if "LEGACY-DB" in ln:
            continue
        out.append(ln)
    assert depth == 0, f"{f}: unclosed BEGIN"
    p.write_text("".join(out))

for f in ("src/services/legacy_classifiers.py", "tests/test_legacy_classifiers.py",
          "scripts/rehearse_legacy_removal.py"):
    pathlib.Path(f).unlink()

# The checklist's remaining manual steps (it says so explicitly).
p = pathlib.Path("tests/test_routes.py"); s = p.read_text()
s = s[: s.index("# --- LEGACY-DB: delete this block")].rstrip() + "\n"
p.write_text(s)
p = pathlib.Path("src/templates/object_detail/container.html.jinja"); s = p.read_text()
p.write_text(s.replace('hx-trigger="load, legacy:changed from:body"', 'hx-trigger="load"'))
print("rehearsal applied")
