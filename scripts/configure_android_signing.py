"""Create a Windows-protected Android signing key and configure GitHub Actions."""
import base64
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
KEY_DIR = ROOT / ".android-signing"
KEY_FILE = KEY_DIR / "budget-splitter.p12"
PASSWORD_FILE = KEY_DIR / "password.dpapi"
REPOSITORY = "Prasanna186/Budget-Splitter"


def protect_password(password: str) -> str:
    env = dict(os.environ, BUDGET_SIGNING_PASSWORD=password)
    env = {key: value for key, value in env.items() if key.upper() != "PSMODULEPATH"}
    command = (
        "$s = ConvertTo-SecureString $env:BUDGET_SIGNING_PASSWORD -AsPlainText -Force; "
        "ConvertFrom-SecureString $s"
    )
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          env=env, capture_output=True, text=True, check=True).stdout.strip()


def recover_password() -> str:
    env = dict(os.environ, BUDGET_PROTECTED_PASSWORD=PASSWORD_FILE.read_text(encoding="utf-8").strip())
    env = {key: value for key, value in env.items() if key.upper() != "PSMODULEPATH"}
    command = (
        "$s = ConvertTo-SecureString $env:BUDGET_PROTECTED_PASSWORD; "
        "$p = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s); "
        "try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($p) } "
        "finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($p) }"
    )
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          env=env, capture_output=True, text=True, check=True).stdout.strip()


def main() -> None:
    if os.name != "nt":
        raise SystemExit("Run this setup on Windows to protect the password with DPAPI.")
    gh = shutil.which("gh") or r"C:\Program Files\GitHub CLI\gh.exe"
    subprocess.run([gh, "auth", "status"], capture_output=True, check=True)
    if KEY_FILE.exists() != PASSWORD_FILE.exists():
        raise SystemExit("Incomplete signing backup. Recover the existing key and password before continuing.")
    if not KEY_FILE.exists():
        KEY_DIR.mkdir(exist_ok=True)
        password = secrets.token_urlsafe(36)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Budget Splitter")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=10000))
                .sign(key, hashes.SHA256()))
        data = pkcs12.serialize_key_and_certificates(
            b"budget-splitter", key, cert, None,
            serialization.BestAvailableEncryption(password.encode()))
        protected = protect_password(password)
        KEY_FILE.write_bytes(data)
        PASSWORD_FILE.write_text(protected, encoding="utf-8")
    else:
        password = recover_password()
    for name, value in (
        ("ANDROID_KEYSTORE_BASE64", base64.b64encode(KEY_FILE.read_bytes()).decode()),
        ("ANDROID_KEYSTORE_PASSWORD", password),
    ):
        result = subprocess.run([gh, "secret", "set", name, "--repo", REPOSITORY],
                                input=value, text=True, capture_output=True)
        if result.returncode:
            raise SystemExit(f"Could not configure {name}. The local key is preserved.")
    print("Android signing secrets configured. Keep the .android-signing folder and a recovery password in a secure backup.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--copy-recovery-password"]:
        env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
        env["BUDGET_RECOVERY_PASSWORD"] = recover_password()
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Set-Clipboard -Value $env:BUDGET_RECOVERY_PASSWORD"],
                       env=env, capture_output=True, check=True)
        print("Recovery password copied. Save it in your password manager, then clear the clipboard.")
    elif sys.argv[1:]:
        raise SystemExit("Usage: configure_android_signing.py [--copy-recovery-password]")
    else:
        main()
