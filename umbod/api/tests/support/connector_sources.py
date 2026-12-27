from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path


def record_bytes(contents: dict[str, bytes]) -> bytes:
    rows = []
    for path, data in contents.items():
        digest = urlsafe_b64encode(sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{path},sha256={digest},{len(data)}\n")
    return "".join(rows).encode()


def write_record(info: Path) -> None:
    record = info / "RECORD"
    contents = {
        str(path.relative_to(info.parent)): path.read_bytes()
        for path in info.parent.rglob("*") if path.is_file() and path != record
    }
    record.write_bytes(record_bytes(contents) + f"{info.name}/RECORD,,\n".encode())
