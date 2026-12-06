"""Native, account-scoped provider credentials. Backend discovery and file fallbacks are never used."""

import sys


class NativeVault:
    def __init__(self):
        self._backend = None

    def _open(self):
        if self._backend is None:
            if sys.platform == "win32":
                from keyring.backends.Windows import WinVaultKeyring

                backend = WinVaultKeyring()
                backend.persist = "local machine"  # Windows' default enterprise persistence can roam.
            elif sys.platform == "darwin":
                from keyring.backends.macOS import Keyring

                backend = Keyring()
            elif sys.platform == "linux" and not hasattr(sys, "getandroidapilevel"):
                from keyring.backends.SecretService import Keyring

                backend = Keyring()
            else:
                raise RuntimeError("No supported account credential store on this platform")
            self._backend = backend
        return self._backend

    def get(self, slot: str) -> str | None:
        return self._open().get_password(slot, "provider")

    def put(self, slot: str, value: str) -> None:
        self._open().set_password(slot, "provider", value)
