import sys
from runpy import run_path

from setuptools import find_namespace_packages, setup

version = run_path("slicebug/version.py")

# Keep cx_Freeze optional for the existing Windows release build.
freeze = {}
if "build_exe" in sys.argv:
    from cx_Freeze import Executable, setup

    freeze = dict(
        executables=[Executable("slicebug/__main__.py", target_name="slicebug")],
        options={
            "build_exe": {
                "excludes": ["tkinter"],
                "zip_include_packages": ["*"],
                "zip_exclude_packages": [],
                "include_files": ["README.md", "docs", "examples"],
            }
        },
    )

setup(
    name="slicebug",
    version=version["VERSION"],
    description="A CLI for controlling Cricut cutters.",
    packages=find_namespace_packages(include=["slicebug", "slicebug.*"]),
    python_requires=">=3.10",
    install_requires=["cryptography>=39", "protobuf==3.19.4"],
    entry_points={
        "console_scripts": [
            "slicebug = slicebug.cli.main:main",
            "slicebug-device = slicebug.cricut.bridge:main",
        ]
    },
    **freeze,
)
