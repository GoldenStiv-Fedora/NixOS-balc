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


def request_power(ip: str, action: str, sudo_password: Optional[str] = None) -> Tuple[bool, str]:
    spec = POWER_ACTIONS.get(action)
    if spec is None:
        return False, f"неизвестное действие: {action}"
    command = f"sudo -n {spec['trigger']}"
    try:
        with SshClient(ip) as ssh:
            code, out, err = ssh.run(command, timeout=20)
            if code != 0 and _needs_password(err + out):
                password = shlex.quote((sudo_password or SSH_PASSWORD or ""))
                fallback = f"printf '%s\\n' {password} | sudo -S -p '' {spec['trigger']}"
                code, out, err = ssh.run(fallback, timeout=20)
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
