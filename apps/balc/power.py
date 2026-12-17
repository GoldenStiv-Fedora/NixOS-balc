"""Перезагрузка и выключение удалённого ПК."""

import shlex
from typing import Tuple

from config import (
    POWER_ACTIONS,
    SSH_PASSWORD,
)
from ssh_client import SshClient, SshError


def request_power(ip: str, action: str) -> Tuple[bool, str]:
    spec = POWER_ACTIONS.get(action)
    if spec is None:
        return False, f"неизвестное действие: {action}"
    command = f"sudo -n {spec['trigger']}"
    try:
        with SshClient(ip) as ssh:
            code, out, err = ssh.run(command, timeout=20)
            if code != 0 and "password is required" in (err + out).lower():
                password = shlex.quote(SSH_PASSWORD)
                fallback = f"printf '%s\\n' {password} | sudo -S {spec['trigger']}"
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
