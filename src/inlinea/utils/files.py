import contextlib
import os
import tempfile


@contextlib.contextmanager
def atomic_write(target: str, mode_source: str):
    """Yield a temporary path that replaces `target` if the block succeeds.

    The destination keeps its permissions; a new file takes mode_source's.
    """
    target = os.path.realpath(target)
    mode_from = target if os.path.exists(target) else mode_source
    mode = os.stat(mode_from).st_mode & 0o777
    fd, tmp_path = tempfile.mkstemp(suffix='.pdf', dir=os.path.dirname(target))
    os.close(fd)
    try:
        yield tmp_path
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
