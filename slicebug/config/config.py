import os.path
import shutil
import sys
from dataclasses import dataclass
from typing import Optional

from slicebug.config.keys import Keys
from slicebug.config.machine_profile import MachineProfile, MachineProfiles
from slicebug.exceptions import UserError


@dataclass
class Config:
    config_root: str
    keys: Optional[Keys]
    profiles: Optional[MachineProfiles]
    profile_name: Optional[str]
    profile: Optional[MachineProfile]

    @classmethod
    def load(cls, config_root, profile_name):
        keys = Keys.load(config_root)
        profiles = MachineProfiles.load(config_root)

        profile_requested = profile_name is not None

        if (
            (profile_name is None)
            and (profiles is not None)
            and (len(profiles.profiles) > 0)
        ):
            # no profile requested, but maybe we can guess one
            if len(profiles.profiles) == 1:
                profile_name = next(iter(profiles.profiles.keys()))
            elif "default" in profiles.profiles:
                profile_name = "default"

        profile = None
        if (
            (profile_name is not None)
            and (profiles is not None)
            and (profile_name in profiles.profiles)
        ):
            profile = profiles.profiles[profile_name]
        elif profile_requested:
            raise UserError(f"Profile {profile_name} does not exist.")

        return cls(
            config_root=config_root,
            keys=keys,
            profiles=profiles,
            profile_name=profile_name,
            profile=profile,
        )

    def create_dirs(self):
        os.makedirs(self.config_root, mode=0o700, exist_ok=True)
        os.makedirs(self.plugin_root(), exist_ok=True)
        os.makedirs(MachineProfiles.profiles_root(self.config_root), exist_ok=True)

    def plugin_root(self):
        return os.path.join(self.config_root, "plugins")

    def device_command(self, driver):
        if driver:
            executable = shutil.which(driver)
            if executable is None:
                raise UserError(f"Cannot run device bridge: {driver}")
            if os.path.basename(executable) == "slicebug-device":
                return [executable, "--config-dir", self.config_root]
            return [executable]

        path = os.path.join(self.plugin_root(), "device-common", "CricutDevice.exe")
        if not os.path.isfile(path):
            raise UserError(
                "CricutDevice.exe is missing.",
                "Import the device plugin or specify --driver.",
            )

        if sys.platform == "linux":
            wine = shutil.which("wine")
            if not wine:
                raise UserError(
                    "Wine is missing.",
                    "Use a compatible --driver or install Wine for the experimental Windows bridge.",
                )
            return [wine, path]
        return [path]

    def usvg_path(self):
        name = "usvg.exe" if sys.platform == "win32" else "usvg"
        path = os.path.join(self.plugin_root(), "usvg", name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
        return shutil.which("usvg")
