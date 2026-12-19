import hashlib, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]

def test_original_files_are_byte_identical():
    for line in (ROOT / "SOURCE_SHA256.txt").read_text().splitlines():
        digest, name = line.split()
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == digest, name
