"""Local crash recovery. Only a manual export may write a CSV."""
import io
import json
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from zlib import error as ZlibError

from PyQt5.QtCore import QIODevice, QLockFile, QSaveFile, QStandardPaths, QThread


def recovery_folder():
    return Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)) / "MBTI" / "Recovery"


class Draft:
    """A separate, locked file for each editor so live windows never recover each other."""
    def __init__(self, path):
        self.path = path
        self.lock = QLockFile(str(path) + ".lock")
        # A long labeling session is not stale. Qt still checks the owning process.
        self.lock.setStaleLockTime(0)

    @classmethod
    def create(cls, folder):
        folder.mkdir(parents=True, exist_ok=True)
        draft = cls(folder / (uuid4().hex + ".mbti"))
        if not draft.lock.tryLock():
            raise OSError("Could not lock the recovery file")
        return draft

    @classmethod
    def available(cls, folder):
        files = sorted(folder.glob("*.mbti"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in files:
            draft = cls(path)
            if draft.lock.tryLock():
                yield draft

    def discard(self):
        try:
            self.path.unlink(missing_ok=True)
        finally:
            self.lock.unlock()

    def metadata(self):
        with ZipFile(self.path) as archive:
            state = json.loads(archive.read("session.json"))
        if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("video"), str):
            raise ValueError("Invalid recovery file")
        return state

    def labels(self, names, count):
        columns = []
        with ZipFile(self.path) as archive:
            if not names or len(archive.infolist()) != len(names)+1:
                raise ValueError("Missing behavior columns")
            for i in range(len(names)):
                entry = archive.getinfo(str(i))
                if entry.file_size != count:
                    raise ValueError("Incorrect label count")
                values = bytearray(archive.read(entry))
                if len(values) != count or values.count(0)+values.count(1) != count:
                    raise ValueError("Invalid label data")
                columns.append(values)
        return columns


READ_ERRORS = (OSError, BadZipFile, ZlibError, KeyError, ValueError, RuntimeError, EOFError,
               TypeError, OverflowError, RecursionError)


class DraftWriter(QThread):
    """Compress a consistent snapshot off the playback thread and replace it atomically."""
    def __init__(self, path, state, columns):
        super().__init__()
        self.path = path
        self.metadata = json.dumps(dict(state, version=1)).encode("utf-8")
        self.columns = [bytes(column) for column in columns]
        self.error = None

    def run(self):
        try:
            buffer = io.BytesIO()
            with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
                archive.writestr("session.json", self.metadata)
                for i, values in enumerate(self.columns):
                    archive.writestr(str(i), values)
            output = QSaveFile(str(self.path))
            if not output.open(QIODevice.WriteOnly):
                raise OSError(output.errorString())
            data = buffer.getvalue()
            if output.write(data) != len(data) or not output.commit():
                raise OSError(output.errorString())
        except Exception as exc:
            self.error = str(exc) or "Unable to write recovery file"
