"""Reúne las licencias de lo que va dentro del paquete. Uso: licenses.py destino"""
import importlib.metadata as md
import re
import sys
from pathlib import Path

target = Path(sys.argv[1])
todo, seen = ["euamopdf"], set()
while todo:
    name = re.sub(r"[-_.]+", "-", todo.pop()).lower()
    if name in seen:
        continue
    seen.add(name)
    try:
        dist = md.distribution(name)
    except md.PackageNotFoundError:  # depende del sistema y aquí no hace falta
        continue
    todo += [re.match(r"[\w.-]+", r)[0] for r in dist.requires or () if "extra ==" not in r]
    if name == "euamopdf":
        continue
    folder = target / f"{name}-{dist.version}"
    folder.mkdir(parents=True, exist_ok=True)
    meta = dist.metadata
    (folder / "INFO.txt").write_text("\n".join(f"{k}: {v}" for k, v in meta.items() if k in (
        "Name", "Version", "License", "License-Expression", "Home-page", "Project-URL") or
        k == "Classifier" and v.startswith("License")) + "\n", encoding="utf-8")
    for f in dist.files or ():
        if re.search(r"licen[cs]e|copying|notice", f.name, re.I) and f.locate().is_file() and f.suffix != ".py":
            (folder / f.name).write_bytes(f.locate().read_bytes())
