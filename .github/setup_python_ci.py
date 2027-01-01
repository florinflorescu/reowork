"""Install locked test dependencies using CPU wheels, never CUDA downloads."""

import subprocess
import sys
import tomllib
from pathlib import Path

packages = tomllib.loads(Path("uv.lock").read_text())["package"]
excluded = {
    package["name"]
    for package in packages
    if package["name"].startswith(("nvidia-", "cuda-"))
    or package["name"] in {"torch", "torchvision", "triton"}
}
command = ["uv", "sync", "--locked", "--extra", "dev", "--python", "3.12"]
if sys.platform != "darwin":
    for name in sorted(excluded):
        command.extend(["--no-install-package", name])
subprocess.run(command, check=True)
if sys.platform != "darwin":
    wheels = [
        f"{package['name']}=={package['version']}"
        for package in packages
        if package["name"] in {"torch", "torchvision"}
    ]
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--no-deps",
            "--index-url",
            "https://download.pytorch.org/whl/cpu",
            *wheels,
        ],
        check=True,
    )
