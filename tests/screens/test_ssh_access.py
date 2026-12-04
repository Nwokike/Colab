"""SSH access dialog: command strings and the mobile split."""

from __future__ import annotations

from types import SimpleNamespace

from screens.session.ssh_access import _mobile, ssh_commands


def test_ssh_commands_match_the_cli():
    commands = ssh_commands("s1", "/tmp/sessions.json", "oauth2")

    assert commands["interactive"] == (
        "colab --auth oauth2 --config /tmp/sessions.json ssh -s s1"
    )
    assert commands["one_shot"].endswith("ssh -s s1 -- <command>")
    assert "ProxyCommand colab --auth oauth2" in commands["proxy"]
    assert "--proxy-mode -s s1" in commands["proxy"]
    assert "Host colab-s1" in commands["proxy"]


def test_ssh_commands_quote_names_and_paths():
    commands = ssh_commands("my session", "/tmp/a b/sessions.json", "adc")

    assert "--auth adc" in commands["interactive"]
    assert "'/tmp/a b/sessions.json'" in commands["interactive"]
    assert "'my session'" in commands["interactive"]
    assert "Host colab-my-session" in commands["proxy"]


def test_mobile_detection():
    class MobilePlatform:
        @staticmethod
        def is_mobile():
            return True

    class DesktopPlatform:
        @staticmethod
        def is_mobile():
            return False

    assert _mobile(SimpleNamespace(platform=MobilePlatform())) is True
    assert _mobile(SimpleNamespace(platform=DesktopPlatform())) is False
