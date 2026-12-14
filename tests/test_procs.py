import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from intandem import procs
from intandem.supervisor.state import SupervisorLock


def test_this_process_is_alive_and_a_reaped_child_is_not() -> None:
    assert procs.pid_alive(os.getpid())
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not procs.pid_alive(child.pid)


def test_checking_a_live_child_does_not_kill_it() -> None:
    # On Windows os.kill(pid, 0) would terminate the child.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert procs.pid_alive(child.pid)
        assert procs.pid_alive(child.pid)
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()


def test_a_second_supervisor_lock_is_refused_and_the_file_stays_readable(tmp_path: Path) -> None:
    path = tmp_path / "supervisor.lock"
    with SupervisorLock(path):
        assert f'"pid": {os.getpid()}' in path.read_text()
        with pytest.raises(RuntimeError, match="another supervisor"), SupervisorLock(path):
            pass
    with SupervisorLock(path):
        pass


@pytest.mark.skipif(not procs.WINDOWS, reason="job objects are Windows-only")
def test_terminating_a_tree_ends_grandchildren() -> None:
    script = (
        "import subprocess, sys, time;"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print(c.pid, flush=True); time.sleep(60)"
    )
    tree = procs.ProcessTree(kill_on_close=True)
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    tree.attach(parent.pid)
    assert parent.stdout is not None
    grandchild = int(parent.stdout.readline())
    assert procs.pid_alive(grandchild)
    assert tree.terminate()
    parent.wait(10)
    tree.close()
    deadline = time.monotonic() + 10
    while procs.pid_alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not procs.pid_alive(grandchild)
