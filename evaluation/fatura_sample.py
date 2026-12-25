"""Takes 4 invoices per FATURA template, chosen by a hash of the file name: python fatura_sample.py <FATURA2.zip> <folder>"""
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = "invoices_dataset_final/"
target = Path(sys.argv[2]) / "sample"
target.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(sys.argv[1]) as archive:
    names = archive.namelist()
    for template in range(1, 51):
        images = [n for n in names if n.startswith(f"{ROOT}images/Template{template}_Instance")]
        for image in sorted(images, key=lambda n: hashlib.md5(n.encode()).hexdigest())[:4]:
            stem = Path(image).stem
            (target / f"{stem}.jpg").write_bytes(archive.read(image))
            (target / f"{stem}.json").write_bytes(archive.read(f"{ROOT}Annotations/Original_Format/{stem}.json"))
