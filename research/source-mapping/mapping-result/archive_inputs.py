"""Read ZIP and 7z collector archives without invoking network services."""

from contextlib import contextmanager
import ctypes as c
from ctypes.util import find_library
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZipFile, is_zipfile


def _file(root: Path, name: str) -> Path:
    # Match ZIP and 7z path conventions and prevent writes outside the temp tree.
    path = Path(name.replace("\\", "/"))
    if not path.parts or path.is_absolute() or ".." in path.parts or ":" in path.parts[0]:
        raise ValueError(f"Unsafe archive member: {name!r}")
    return root / path


def _extract_zip(archive: Path, root: Path, source: str) -> None:
    with ZipFile(archive) as payload:
        members = [member for member in payload.infolist() if not member.is_dir()]
        selected = [member for member in members if source in Path(member.filename).parts]
        for member in selected or members:
            path = _file(root, member.filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            with payload.open(member) as infile, path.open("wb") as outfile:
                copyfileobj(infile, outfile)


def _extract_7z(archive: Path, root: Path) -> None:
    library = find_library("archive")
    if not library:
        raise RuntimeError("7z input requires libarchive or an already extracted input directory")
    lib = c.CDLL(library)
    for name, result, *parameters in (
        ("archive_read_new", c.c_void_p),
        ("archive_read_support_filter_all", c.c_int, c.c_void_p),
        ("archive_read_support_format_7zip", c.c_int, c.c_void_p),
        ("archive_read_open_filename", c.c_int, c.c_void_p, c.c_char_p, c.c_size_t),
        ("archive_read_next_header", c.c_int, c.c_void_p, c.POINTER(c.c_void_p)),
        ("archive_entry_pathname", c.c_char_p, c.c_void_p),
        ("archive_entry_filetype", c.c_int, c.c_void_p),
        ("archive_read_data", c.c_ssize_t, c.c_void_p, c.c_void_p, c.c_size_t),
        ("archive_read_free", c.c_int, c.c_void_p),
        ("archive_error_string", c.c_char_p, c.c_void_p),
    ):
        function = getattr(lib, name)
        function.restype = result
        function.argtypes = parameters

    reader = lib.archive_read_new()
    if not reader:
        raise RuntimeError("Could not initialize libarchive")

    def check(result: int) -> int:
        if result < 0:
            error = lib.archive_error_string(reader) or b"Unknown archive read error"
            raise ValueError(error.decode(errors="replace"))
        return result

    try:
        check(lib.archive_read_support_filter_all(reader))
        check(lib.archive_read_support_format_7zip(reader))
        check(lib.archive_read_open_filename(reader, bytes(archive), 65536))
        entry = c.c_void_p()
        buffer = c.create_string_buffer(1024 * 1024)
        while check(lib.archive_read_next_header(reader, c.byref(entry))) == 0:
            name = lib.archive_entry_pathname(entry).decode()
            path = _file(root, name)
            kind = lib.archive_entry_filetype(entry)
            if kind == 0o040000:
                continue
            if kind != 0o100000:
                raise ValueError(f"Unsupported archive member: {name!r}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as outfile:
                while count := check(lib.archive_read_data(reader, buffer, len(buffer))):
                    outfile.write(buffer.raw[:count])
    finally:
        lib.archive_read_free(reader)


@contextmanager
def archive_tree(path: Path, source: str):
    """Provide a readable directory for an archive or an existing extraction."""
    path = Path(path)
    if path.is_dir():
        yield path
        return
    with TemporaryDirectory(prefix=f"mapping-{source}-") as temp:
        root = Path(temp)
        if is_zipfile(path):
            _extract_zip(path, root, source)
        else:
            _extract_7z(path, root)
        yield root
