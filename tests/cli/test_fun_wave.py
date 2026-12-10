"""Unit tests for the `fun_wave1..5` joke command groups.

The fun waves are not attached to the main app (discovery is never
called in production), so each module's own Typer app is invoked
directly. Commands call the pure orchestrator `fun_wave*` helpers and
only echo their output; they need no API.
"""

import pytest
from typer.testing import CliRunner

from cli.ipilot.commands import fun_wave1, fun_wave2, fun_wave3, fun_wave4, fun_wave5


@pytest.fixture
def runner():
    return CliRunner()


def _check(result):
    assert result.exit_code == 0, result.output
    assert result.output.strip()


class TestFunWave1:
    def test_wetter(self, runner):
        _check(runner.invoke(fun_wave1.app, ["wetter"]))

    def test_horoskop(self, runner):
        _check(runner.invoke(fun_wave1.app, ["horoskop", "api"]))

    def test_blame_poetic(self, runner):
        _check(runner.invoke(fun_wave1.app, ["blame-poetic", "kaputtes Deploy"]))


class TestFunWave2:
    def test_morse(self, runner):
        _check(runner.invoke(fun_wave2.app, ["morse"]))

    def test_aquarium(self, runner):
        _check(runner.invoke(fun_wave2.app, ["aquarium"]))

    def test_wrapped(self, runner):
        _check(runner.invoke(fun_wave2.app, ["wrapped"]))


class TestFunWave3:
    def test_tatort(self, runner):
        _check(runner.invoke(fun_wave3.app, ["tatort"]))

    def test_echolot(self, runner):
        _check(runner.invoke(fun_wave3.app, ["echolot"]))

    def test_flaschenpost(self, runner):
        _check(runner.invoke(fun_wave3.app, ["flaschenpost", "Hallo Welt"]))


class TestFunWave4:
    def test_karte(self, runner):
        _check(runner.invoke(fun_wave4.app, ["karte"]))

    def test_karte_prod_is_refused(self, runner):
        result = runner.invoke(fun_wave4.app, ["karte", "--umgebung", "prod"])
        assert result.exit_code == 3
        assert "Verweigert" in result.output

    def test_domino(self, runner):
        _check(runner.invoke(fun_wave4.app, ["domino"]))


class TestFunWave5:
    def test_krimi(self, runner):
        _check(
            runner.invoke(
                fun_wave5.app,
                ["krimi", "api", "03:00", "ein Tippfehler im Config-Map"],
            )
        )

    def test_tagebuch(self, runner):
        _check(runner.invoke(fun_wave5.app, ["tagebuch", "api"]))

    def test_erklaeren(self, runner):
        _check(runner.invoke(fun_wave5.app, ["erklaeren"]))

    def test_abschied(self, runner):
        _check(runner.invoke(fun_wave5.app, ["abschied", "api"]))
