import tomllib
from pathlib import Path
from subprocess import run

# Pyodide supplies WebAssembly wheels unavailable in the desktop lock.
PYODIDE_WHEELS = {
    ("cffi", "2.0.0", "9ae1a61096321cef7248e02293f42d000fa87b73a3e795705a2444290590459d"),
    ("cryptography", "47.0.0", "0b41491ced2cf85046559cac2502e875492cbef6d332addafa680e41be27f0ad"),
}


def wheels():
    for package in tomllib.loads(Path("pylock.toml").read_text(encoding="utf-8"))["packages"]:
        for wheel in package["wheels"]:
            yield package["name"], package["version"], wheel["hashes"]["sha256"]


if __name__ == "__main__":
    run(["uv", "export", "--locked", "--no-emit-project", "-o", "pylock.toml", "--quiet"], check=True)
    locked = set(wheels())
    run(["pywrangler", "sync", "--force"], check=True)
    for name, version, digest in set(wheels()) - locked - PYODIDE_WHEELS:
        raise SystemExit(f"Unrecognised Worker wheel for {name} {version} ({digest})")
