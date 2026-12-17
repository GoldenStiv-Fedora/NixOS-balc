"""Перезагрузка и выключение удалённого ПК."""

import shlex
from typing import Optional, Tuple

from config import (
    POWER_ACTIONS,
    SSH_PASSWORD,
)
from ssh_client import SshClient, SshError


def _needs_password(text: str) -> bool:
    lowered = (text or "").lower()
    # Любое упоминание пароля/sudo-пароля: пробуем fallback через sudo -S.
    return ("password" in lowered) or ("парол" in lowered)


def _command_missing(text: str) -> bool:
    lowered = (text or "").lower()
    markers = (
        "command not found",
        "команда не найдена",
        "no such file or directory",
        "not found",
    )
    return any(marker in lowered for marker in markers)


def _run_sudo(ssh: SshClient, trigger: str, sudo_password: Optional[str], timeout: int = 20):
    command = f"sudo -n {trigger}"
    code, out, err = ssh.run(command, timeout=timeout)
    if code != 0 and _needs_password(err + out):
        password = shlex.quote((sudo_password or SSH_PASSWORD or ""))
        fallback = f"printf '%s\\n' {password} | sudo -S -p '' {trigger}"
        code, out, err = ssh.run(fallback, timeout=timeout)
    return code, out, err


def request_power(ip: str, action: str, sudo_password: Optional[str] = None) -> Tuple[bool, str]:
    spec = POWER_ACTIONS.get(action)
    if spec is None:
        return False, f"неизвестное действие: {action}"
    try:
        with SshClient(ip) as ssh:
            code, out, err = _run_sudo(ssh, spec["trigger"], sudo_password)
            # Если на ПК ещё не развёрнут триггер из git-sync.nix, используем
            # прямую команду systemctl (работает с паролем sudo).
            if code != 0 and _command_missing(err + out):
                direct = spec.get("direct")
                if direct:
                    code, out, err = _run_sudo(ssh, direct, sudo_password)
    except SshError as exc:
        # При выключении/перезагрузке SSH может оборваться после приёма команды.
        text = str(exc)
        lowered = text.lower()
        if "socket is closed" in lowered or "session is closed" in lowered:
            return True, spec["ok"]
        return False, text

    if code != 0:
        detail = (err or out).strip()
        lowered = detail.lower()
        if "closed" in lowered:
            return True, spec["ok"]
        return False, detail or f"код {code}"
    return True, spec["ok"]
