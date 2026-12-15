"""The conftest guard: no test starts a program that shows on the user's screen (tests/conftest.py)."""
import subprocess

import conftest
import pytest


@pytest.mark.parametrize("argv", [["zenity", "--question"], ["/usr/bin/notify-send", "x"], "zenity --info",
                                  ["gdbus", "call"], ["ptyxis", "--new-window"], ["tmux", "new-window"]])
def test_screen_programs_are_refused_and_recorded(request, argv):
    with pytest.raises(FileNotFoundError, match="tests may not start"):
        subprocess.run(argv, shell=isinstance(argv, str))
    started = request.node.screen_programs_started
    assert started == [conftest._screen_program(argv)]  # recorded: the fixture fails a test that did this …
    started.clear()  # … so this test, which did it on purpose, clears the record


def test_swallowed_errors_are_still_recorded(request):
    try:
        subprocess.Popen(["zenity", "--info"])
    except OSError:
        pass  # code under test may catch the error and carry on; the record still fails the test
    assert request.node.screen_programs_started == ["zenity"]
    request.node.screen_programs_started.clear()


def test_a_stand_in_in_a_temporary_folder_is_allowed(tmp_path):
    fake = tmp_path / "xterm"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    assert conftest._screen_program([str(fake)]) is None
    assert conftest._screen_program(["xterm"], {"PATH": str(tmp_path)}) is None
    assert subprocess.run([str(fake)]).returncode == 0


def test_other_programs_still_run():
    assert subprocess.run(["true"]).returncode == 0
    assert conftest._screen_program(["true"]) is None and conftest._screen_program([]) is None
