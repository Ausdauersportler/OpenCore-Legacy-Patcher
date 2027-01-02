"""
graphics_audio.py: Graphics and audio OpenCore configuration builder.
"""

import binascii
import logging
import shutil

from pathlib import Path

from . import support

from .. import constants

from ..support import utilities
from ..detections import device_probe

from ..datasets import (
    smbios_data,
    model_array,
    os_data,
    cpu_data,
    video_bios_data
)


NVRAM_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
IMAC10_11_MXM_MODELS = ["iMac11,1", "iMac11,2", "iMac11,3", "iMac10,1"]
IMAC12_MXM_MODELS = ["iMac12,1", "iMac12,2"]
IMAC9_10_MXM_MODELS = ["iMac9,1", "iMac10,1"]
IMAC11_ALT_GPU_PATH = "PciRoot(0x0)/Pci(0x3,0x0)/Pci(0x0,0x0)"
DEFAULT_MXM_GPU_PATH = "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"
IGPU_PATH = "PciRoot(0x0)/Pci(0x2,0x0)"

AMD_LEGACY_GCN_ARCHS = [
    device_probe.AMD.Archs.Legacy_GCN_7000,
    device_probe.AMD.Archs.Legacy_GCN_8000,
    device_probe.AMD.Archs.Legacy_GCN_9000,
]
AMD_PRE_AVX2_KDK_ARCHS = [
    device_probe.AMD.Archs.Polaris,
    device_probe.AMD.Archs.Polaris_Spoof,
    device_probe.AMD.Archs.Vega,
    device_probe.AMD.Archs.Navi,
]
AMD_MXM_ARCHS = AMD_LEGACY_GCN_ARCHS + AMD_PRE_AVX2_KDK_ARCHS
NVIDIA_WEB_MXM_ARCHS = [device_probe.NVIDIA.Archs.Maxwell, device_probe.NVIDIA.Archs.Pascal]


def _unhex(value: str) -> bytes:
    return binascii.unhexlify(value)


def _amd_base_properties() -> dict:
    return {
        "shikigva": 128,
        "unfairgva": 1,
        "agdpmod": "pikera",
        "rebuild-device-tree": 1,
        "enable-gva-support": 1,
    }


def _amd_power_gate_properties() -> dict:
    return {
        "CAIL,CAIL_DisableDrmdmaPowerGating": 1,
        "CAIL,CAIL_DisableGfxCGPowerGating": 1,
        "CAIL,CAIL_DisableUVDPowerGating": 1,
        "CAIL,CAIL_DisableVCEPowerGating": 1,
    }


def _amd_lexa_properties() -> dict:
    return {
        "model": "AMD Radeon Pro WX 3200",
        "device-id": _unhex("FF67"),
        "no-gfx-spoof": _unhex("01000000"),
    }


def _nvidia_backlight_properties() -> dict:
    return {
        "applbkl": _unhex("01000000"),
        "@0,backlight-control": _unhex("01000000"),
        "@0,built-in": _unhex("01000000"),
        "shikigva": 256,
        "agdpmod": "vit9696",
    }


def _nvidia_web_backlight_properties() -> dict:
    return {
        "@0,backlight-control": _unhex("01000000"),
        "@0,built-in": _unhex("01000000"),
        "@0,display-cfg": _unhex("ffffffff"),
        "@0,display-connect-flags": _unhex("04000000"),
        "@0,pwm-info": _unhex("0218006478690000102700008c0a00000004000000000000"),
        "APPL,backlight-control": _unhex("01000000"),
        "agdpmod": "vit9696",
        "applbkl": _unhex("01000000"),
        "shikigva": 40,
        "disable-metal": 1,
        "force-compat": 1,
    }


def _disabled_igpu_properties(include_ioname: bool = False) -> dict:
    properties = {
        "name": _unhex("23646973706C6179"),
        "class-code": _unhex("FFFFFFFF"),
    }
    if include_ioname:
        properties["IOName"] = "#display"
    return properties


class BuildGraphicsAudio:
    """
    Build Library for Graphics and Audio Support

    Invoke from build.py
    """

    def __init__(self, model: str, global_constants: constants.Constants, config: dict) -> None:
        self.model: str = model
        self.config: dict = config
        self.constants: constants.Constants = global_constants
        self.computer: device_probe.Computer = self.constants.computer
        self.build_support = support.BuildSupport(self.model, self.constants, self.config)

        self.gfx0_path = None

        self._build()

    def _build(self) -> None:
        """
        Kick off Graphics and Audio Build Process
        """

        self._imac_mxm_patching()
        self._graphics_handling()
        self._audio_handling()
        self._firmware_handling()
        self._spoof_handling()
        self._ioaccel_workaround()

    def _nvram(self) -> dict:
        return self.config["NVRAM"]["Add"][NVRAM_GUID]

    def _boot_args(self) -> str:
        return self._nvram()["boot-args"]

    def _append_boot_args(self, arguments: str) -> None:
        self._nvram()["boot-args"] += arguments

    def _kext_enabled(self, bundle_path: str) -> bool:
        return self.build_support.get_kext_by_bundle_path(bundle_path)["Enabled"] is True

    def _enable_kext(self, bundle_path: str, version: str, path: Path) -> None:
        self.build_support.enable_kext(bundle_path, version, path)

    def _enable_whatevergreen(self, navi_build: bool) -> None:
        if navi_build:
            self._enable_kext("WhateverGreen.kext", self.constants.whatevergreen_navi_version, self.constants.whatevergreen_navi_path)
        else:
            self._enable_kext("WhateverGreen.kext", self.constants.whatevergreen_version, self.constants.whatevergreen_path)

    def _enable_whatevergreen_if_needed(self, navi_build: bool) -> None:
        if not self._kext_enabled("WhateverGreen.kext"):
            self._enable_whatevergreen(navi_build)

    def _set_device_properties(self, path: str, properties: dict) -> None:
        self.config["DeviceProperties"]["Add"][path] = dict(properties)

    def _update_device_properties(self, path: str, properties: dict) -> None:
        self.config["DeviceProperties"]["Add"][path].update(properties)

    def _graphics_handling(self) -> None:
        """
        Graphics handling for Mac Pros and Nvidia Web Driver GPUs.
        """

        if self.constants.allow_oc_everywhere is False and self.constants.serial_settings != "None":
            if not self._kext_enabled("WhateverGreen.kext"):
                # The Navi-patched WhateverGreen build is a superset of stock 1.7.2.
                self._enable_whatevergreen(navi_build=True)

        if self.model in model_array.MacPro:
            self._mac_pro_graphics_handling()

        self._nvidia_web_driver_handling()

    def _mac_pro_graphics_handling(self) -> None:
        if not self.constants.custom_model:
            for i, device in enumerate(self.computer.gpus):
                logging.info(f"- Found dGPU ({i + 1}): {utilities.friendly_hex(device.vendor_id)}:{utilities.friendly_hex(device.device_id)}")
                self.config["#Revision"][f"Hardware-MacPro-dGPU-{i + 1}"] = f"{utilities.friendly_hex(device.vendor_id)}:{utilities.friendly_hex(device.device_id)}"

                if device.pci_path and device.acpi_path:
                    logging.info(f"- Found dGPU ({i + 1}) at {device.pci_path}")
                    if isinstance(device, device_probe.AMD):
                        logging.info("- Adding Mac Pro, Xserve DRM patches")
                        self._set_device_properties(device.pci_path, {
                            "shikigva": 128,
                            "unfairgva": 1,
                            "rebuild-device-tree": 1,
                            "agdpmod": "pikera",
                            "enable-gva-support": 1,
                        })
                    elif isinstance(device, device_probe.NVIDIA):
                        logging.info("- Enabling Nvidia Output Patch")
                        self._set_device_properties(device.pci_path, {
                            "rebuild-device-tree": 1,
                            "agdpmod": "vit9696",
                        })
                        self.config["UEFI"]["Quirks"]["ForgeUefiSupport"] = True
                        self.config["UEFI"]["Quirks"]["ReloadOptionRoms"] = True
                else:
                    logging.info(f"- Failed to find Device path for dGPU {i + 1}")
                    if isinstance(device, device_probe.AMD):
                        logging.info("- Adding Mac Pro, Xserve DRM patches")
                        if "shikigva=128 unfairgva=1" not in self._boot_args():
                            logging.info("- Falling back to boot-args")
                            self._append_boot_args(" shikigva=128 unfairgva=1 agdpmod=pikera radgva=1" + (
                                " -wegtree" if "-wegtree" not in self._boot_args() else ""
                            ))
                    elif isinstance(device, device_probe.NVIDIA):
                        logging.info("- Enabling Nvidia Output Patch")
                        if "-wegtree agdpmod=vit9696" not in self._boot_args():
                            logging.info("- Falling back to boot-args")
                            self._append_boot_args(" -wegtree agdpmod=vit9696")
                        self.config["UEFI"]["Quirks"]["ForgeUefiSupport"] = True
                        self.config["UEFI"]["Quirks"]["ReloadOptionRoms"] = True

            if not self.computer.gpus:
                logging.info("- No socketed dGPU found")
        else:
            logging.info("- Adding Mac Pro, Xserve DRM patches")
            self._append_boot_args(" shikigva=128 unfairgva=1 -wegtree")

        if not self._kext_enabled("WhateverGreen.kext"):
            # MacPro3,1-5,1 with Navi/RDNA2 GPUs need the Navi fixes as well.
            self._enable_whatevergreen(navi_build=True)

    def _nvidia_web_driver_handling(self) -> None:
        if self.constants.custom_model:
            return

        for i, device in enumerate(self.computer.gpus):
            if not isinstance(device, device_probe.NVIDIA):
                continue
            if not (
                device.arch in [device_probe.NVIDIA.Archs.Fermi, device_probe.NVIDIA.Archs.Maxwell, device_probe.NVIDIA.Archs.Pascal] or
                (self.constants.force_nv_web is True and device.arch in [device_probe.NVIDIA.Archs.Tesla, device_probe.NVIDIA.Archs.Kepler])
            ):
                continue

            logging.info(f"- Enabling Web Driver Patches for GPU ({i + 1}): {utilities.friendly_hex(device.vendor_id)}:{utilities.friendly_hex(device.device_id)}")
            if device.pci_path and device.acpi_path:
                if device.pci_path in self.config["DeviceProperties"]["Add"]:
                    self.config["DeviceProperties"]["Add"][device.pci_path].update({"disable-metal": 1, "force-compat": 1})
                else:
                    self._set_device_properties(device.pci_path, {"disable-metal": 1, "force-compat": 1})
            elif "ngfxgl=1 ngfxcompat=1" not in self._boot_args():
                self._append_boot_args(" ngfxgl=1 ngfxcompat=1")

            self._enable_whatevergreen(navi_build=False)
            self._nvram().update({"nvda_drv": _unhex("31")})
            if "nvda_drv" not in self.config["NVRAM"]["Delete"][NVRAM_GUID]:
                self.config["NVRAM"]["Delete"][NVRAM_GUID] += ["nvda_drv"]

    def _backlight_path_detection(self) -> None:
        """
        iMac MXM dGPU Backlight DevicePath Detection
        """

        if not self.constants.custom_model and not self.constants.metal_build:
            for i, device in enumerate(self.computer.gpus):
                logging.info(f"- Found dGPU ({i + 1}): {utilities.friendly_hex(device.vendor_id)}:{utilities.friendly_hex(device.device_id)}")
                self.config["#Revision"][f"Hardware-iMac-dGPU-{i + 1}"] = f"{utilities.friendly_hex(device.vendor_id)}:{utilities.friendly_hex(device.device_id)}"

                # Work-around for AMD Navi MXM cards with PCIe bridge
                if not self.computer.dgpu:
                    self.computer.dgpu = self.computer.gpus[i]

                if device.pci_path != self.computer.dgpu.pci_path:
                    logging.info("- device path and GFX0 Device path are different")
                    self.gfx0_path = device.pci_path
                    logging.info(f"- Set GFX0 Device Path: {self.gfx0_path}")
                    self.computer.dgpu.device_id = device.device_id
                    self.device_id = device.device_id
                    logging.info(f"- Found GPU Arch: {device.arch}")
                    if device.arch in [device_probe.AMD.Archs.Navi]:
                        self.computer.dgpu.arch = device.arch
                else:
                    self.gfx0_path = self.computer.dgpu.pci_path
                    logging.info(f"- Found GFX0 Device Path: {self.gfx0_path}")
                    logging.info(f"- Found GPU Arch: {self.computer.dgpu.arch}")
            return

        if not self.constants.custom_model:
            logging.info("- Failed to find GFX0 Device path, falling back on known logic")
        if self.model in ["iMac11,1", "iMac11,3"]:
            self.gfx0_path = IMAC11_ALT_GPU_PATH
        elif self.model in ["iMac9,1", "iMac10,1"]:
            self.gfx0_path = "PciRoot(0x0)/Pci(0xc,0x0)/Pci(0x0,0x0)"
        else:
            self.gfx0_path = DEFAULT_MXM_GPU_PATH

    def _apply_nvidia_mxm_properties(self, backlight_path: str, properties: dict) -> None:
        if self.model in IMAC10_11_MXM_MODELS:
            self._set_device_properties(backlight_path, properties)
            if self.constants.custom_model and self.model == "iMac11,2":
                # iMac11,2 can use either x16 root port when hardware detection is unavailable.
                self._set_device_properties(IMAC11_ALT_GPU_PATH, properties)
        elif self.model in IMAC12_MXM_MODELS:
            self._set_device_properties(backlight_path, properties)
            logging.info("- Disabling unsupported iGPU")
            self._set_device_properties(IGPU_PATH, _disabled_igpu_properties())

    def _finish_nvidia_mxm_patch(self) -> None:
        shutil.copy(self.constants.backlight_injector_path, self.constants.kexts_path)
        self.build_support.get_kext_by_bundle_path("BacklightInjector.kext")["Enabled"] = True
        self.config["UEFI"]["Quirks"]["ForgeUefiSupport"] = True
        self.config["UEFI"]["Quirks"]["ReloadOptionRoms"] = True

    def _nvidia_mxm_patch(self, backlight_path: str) -> None:
        """
        iMac Nvidia Kepler MXM Handler
        """

        if not self._kext_enabled("WhateverGreen.kext"):
            self._enable_whatevergreen(navi_build=True)

        if self.model in IMAC10_11_MXM_MODELS + IMAC12_MXM_MODELS:
            logging.info("- Adding Nvidia Brightness Control and DRM patches")
        self._apply_nvidia_mxm_properties(backlight_path, _nvidia_backlight_properties())
        self._finish_nvidia_mxm_patch()

    def _nvidia_web_mxm_patch(self, backlight_path: str) -> None:
        """
        iMac Nvidia Maxwell/Pascal MXM Handler (Web Driver)
        """

        if not self._kext_enabled("WhateverGreen.kext"):
            self._enable_whatevergreen(navi_build=False)

        if self.model in IMAC10_11_MXM_MODELS + IMAC12_MXM_MODELS:
            logging.info("- Adding Nvidia Maxwell/Pascal Brightness Control and Web Driver patches")
        self._apply_nvidia_mxm_properties(backlight_path, _nvidia_web_backlight_properties())

        self._nvram().update({"nvda_drv": _unhex("31")})
        self._finish_nvidia_mxm_patch()

    def _amd_auto_properties(self, backlight_path: str) -> None:
        if self.computer.dgpu.device_id == 0x7340:
            logging.info("- Adding AMD RX5500XT vBIOS injection")
            properties = _amd_base_properties()
            properties["ATY,bin_image"] = _unhex(video_bios_data.RX5500XT_64K)
            self._set_device_properties(backlight_path, properties)
            logging.info("- Adding AMD RX5500XT boot-args")
            self._append_boot_args(" agdpmod=pikera applbkl=3")
        elif self.computer.dgpu.device_id == 0x73FF:
            logging.info("- Adding AMD RX6600M vBIOS injection")
            properties = {"model": "AMD Radeon RX6600M"}
            properties.update(_amd_base_properties())
            properties["ATY,bin_image"] = _unhex(video_bios_data.RX6600M_64K)
            self._set_device_properties(backlight_path, properties)
            logging.info("- Adding AMD RX6600M boot-args")
            self._append_boot_args(" agdpmod=pikera applbkl=3")
        elif self.computer.dgpu.device_id_unspoofed == 0x6981:
            logging.info("- Adding AMD WX3200 device spoofing")
            properties = _amd_base_properties()
            properties.update(_amd_lexa_properties())
            self._set_device_properties(backlight_path, properties)
        else:
            self._set_device_properties(backlight_path, _amd_base_properties())

    def _amd_manual_model_patches(self, backlight_path: str) -> None:
        if self.constants.imac_model == "GCN":
            logging.info("- Adding Legacy GCN Power Gate Patches")
            power_gate_properties = _amd_power_gate_properties()
            self._update_device_properties(backlight_path, power_gate_properties)
            if self.model == "iMac11,2":
                self._update_device_properties(IMAC11_ALT_GPU_PATH, power_gate_properties)
        elif self.constants.imac_model == "Lexa":
            logging.info("- Adding Lexa Spoofing Patches")
            lexa_properties = _amd_lexa_properties()
            self._update_device_properties(backlight_path, lexa_properties)
            if self.model == "iMac11,2":
                self._update_device_properties(IMAC11_ALT_GPU_PATH, lexa_properties)
        elif self.constants.imac_model in ["Navi", "RDNA2"]:
            is_navi = self.constants.imac_model == "Navi"
            logging.info(f"- Adding {self.constants.imac_model} Spoofing Patches")
            navi_backlight_path = backlight_path + "/Pci(0x0,0x0)/Pci(0x0,0x0)"
            properties = {
                "ATY,bin_image": _unhex(video_bios_data.RX5500XT_64K if is_navi else video_bios_data.RX6600M_64K),
                "shikigva": 128,
                "unfairgva": 1,
                "rebuild-device-tree": 1,
                "enable-gva-support": 1,
            }
            if not is_navi:
                properties = {"model": "AMD Radeon RX6600M", **properties}
            self._set_device_properties(navi_backlight_path, properties)
            logging.info(f"- Adding AMD {'RX5500XT' if is_navi else 'RX6600M'} boot-args")
            self._append_boot_args(" agdpmod=pikera applbkl=3")

    def _amd_add_backlight_limit(self) -> None:
        if not self.model.startswith("iMac"):
            return
        is_navi = (
            (self.constants.metal_build and self.constants.imac_model == "Navi") or
            (not self.constants.custom_model and self.computer.dgpu.arch == device_probe.AMD.Archs.Navi)
        )
        if not is_navi:
            return
        if any(arg.startswith("radbklmax=") for arg in self._boot_args().split()):
            return
        logging.info("- Adding radbklmax=75 boot-arg")
        self._append_boot_args(" radbklmax=75")

    def _amd_apply_model_patches(self) -> None:
        if self.constants.custom_model and self.model == "iMac11,2":
            # Stock iMac11,2 uses Pci(0x1,0x0); Lynnfield-upgraded systems use Pci(0x3,0x0).
            self._set_device_properties(IMAC11_ALT_GPU_PATH, _amd_base_properties())

        if self.model in IMAC12_MXM_MODELS:
            logging.info("- Disabling unsupported iGPU")
            self._set_device_properties(IGPU_PATH, _disabled_igpu_properties())
        elif self.model in IMAC9_10_MXM_MODELS:
            self._enable_kext("AAAMouSSE.kext", self.constants.mousse_version, self.constants.mousse_path)

    def _amd_apply_automatic_power_gate_patch(self, backlight_path: str) -> None:
        if self.constants.custom_model or self.constants.metal_build or not self.computer or not self.computer.dgpu:
            return
        if self.computer.dgpu.arch != device_probe.AMD.Archs.Legacy_GCN_7000:
            return
        logging.info("- Adding Legacy GCN Power Gate Patches")
        self._update_device_properties(backlight_path, _amd_power_gate_properties())

    def _amd_mxm_patch(self, backlight_path: str) -> None:
        """
        iMac AMD GCN and Navi MXM Handler
        """

        logging.info("- Adding AMD DRM patches")
        self._enable_whatevergreen_if_needed(navi_build=True)
        self._amd_add_backlight_limit()

        if self.model == "iMac9,1":
            logging.info("- Adding iMac9,1 Brightness Control and DRM patches")
            self._enable_kext("BacklightInjector.kext", self.constants.backlight_injectorA_version, self.constants.backlight_injectorA_path)

        if not self.constants.custom_model and not self.constants.metal_build:
            self._amd_auto_properties(backlight_path)
        else:
            self._set_device_properties(backlight_path, _amd_base_properties())

        self._amd_apply_model_patches()
        self._amd_apply_automatic_power_gate_patch(backlight_path)
        self._amd_manual_model_patches(backlight_path)

    def _audio_handling(self) -> None:
        """
        Audio Handler
        """

        if (self.model in model_array.LegacyAudio or self.model in model_array.MacPro) and self.constants.set_alc_usage is True:
            self._enable_kext("AppleALC.kext", self.constants.applealc_version, self.constants.applealc_path)

        if self.constants.set_alc_usage is True:
            if smbios_data.smbios_dictionary[self.model]["Max OS Supported"] <= os_data.os_data.high_sierra:
                # Models dropped in Mojave also lost Audio support.
                if not (self.model.startswith("Xserve") or self.model in ["MacPro4,1", "iMac7,1", "iMac8,1"]):
                    hdef_path = "PciRoot(0x0)/Pci(0x8,0x0)" if "nForce Chipset" in smbios_data.smbios_dictionary[self.model] else "PciRoot(0x0)/Pci(0x1b,0x0)"
                    if self.model == "MacPro3,1":
                        # MacPro3,1's original layout is already in use in AppleALC.
                        self._set_device_properties(hdef_path, {
                            "apple-layout-id": 90,
                            "use-apple-layout-id": 1,
                            "alc-layout-id": 13,
                        })
                    else:
                        self._set_device_properties(hdef_path, {
                            "apple-layout-id": 90,
                            "use-apple-layout-id": 1,
                            "use-layout-id": 1,
                        })
                    self._enable_kext("AppleALC.kext", self.constants.applealc_version, self.constants.applealc_path)
            elif (self.model.startswith("MacPro") and self.model != "MacPro6,1") or self.model.startswith("Xserve"):
                # Used to enable Audio support for non-standard dGPUs.
                self._enable_kext("AppleALC.kext", self.constants.applealc_version, self.constants.applealc_path)

        # AppleALC is temporarily held at 1.6.3 and requires the Lilu beta override.
        if self._kext_enabled("AppleALC.kext"):
            if "-lilubetaall" not in self._boot_args():
                self._append_boot_args(" -lilubetaall")

    def _firmware_handling(self) -> None:
        """
        Firmware Handler
        """

        if "UGA Graphics" in smbios_data.smbios_dictionary[self.model]:
            logging.info("- Adding UGA to GOP Patch")
            self.config["UEFI"]["Output"]["GopPassThrough"] = "Apple"

        if self.constants.software_demux is True and self.model in ["MacBookPro8,2", "MacBookPro8,3"]:
            logging.info("- Enabling software demux")
            self.build_support.get_item_by_kv(self.config["ACPI"]["Add"], "Path", "SSDT-DGPU.aml")["Enabled"] = True
            self.build_support.get_item_by_kv(self.config["ACPI"]["Patch"], "Comment", "_INI to XINI")["Enabled"] = True
            shutil.copy(self.constants.demux_ssdt_path, self.constants.acpi_path)
            self._set_device_properties(DEFAULT_MXM_GPU_PATH, {
                "class-code": _unhex("FFFFFFFF"),
                "device-id": _unhex("FFFF0000"),
                "IOName": "Dortania Disabled Card",
                "name": "Dortania Disabled Card",
            })
            self.config["DeviceProperties"]["Delete"][DEFAULT_MXM_GPU_PATH] = ["class-code", "device-id", "IOName", "name"]
            self._enable_kext("AMDGPUWakeHandler.kext", self.constants.gpu_wake_version, self.constants.gpu_wake_path)

        if self.constants.dGPU_switch is True and "Switchable GPUs" in smbios_data.smbios_dictionary[self.model]:
            logging.info("- Allowing GMUX switching in Windows")
            self.config["Booter"]["Quirks"]["SignalAppleOS"] = True

        if self.constants.force_output_support is True:
            logging.info("- Forcing GOP Support")
            self.config["UEFI"]["Quirks"]["ForgeUefiSupport"] = True
            self.config["UEFI"]["Quirks"]["ReloadOptionRoms"] = True

        if self.constants.amd_gop_injection is True:
            logging.info("- Adding AMDGOP.efi")
            shutil.copy(self.constants.amd_gop_driver_path, self.constants.drivers_path)
            self.build_support.get_efi_binary_by_path("AMDGOP.efi", "UEFI", "Drivers")["Enabled"] = True

        if self.constants.nvidia_kepler_gop_injection is True:
            logging.info("- Adding NVGOP_GK.efi")
            shutil.copy(self.constants.nvidia_kepler_gop_driver_path, self.constants.drivers_path)
            self.build_support.get_efi_binary_by_path("NVGOP_GK.efi", "UEFI", "Drivers")["Enabled"] = True

    def _install_override_kext(self, plist_name: str, kext_name: str, kext_folder: Path, contents_folder: Path) -> None:
        map_path = Path(self.constants.plist_folder_path) / Path(f"{plist_name}/Info.plist")
        Path(kext_folder).mkdir()
        Path(contents_folder).mkdir()
        shutil.copy(map_path, contents_folder)
        self.build_support.get_kext_by_bundle_path(kext_name)["Enabled"] = True

    def _spoof_handling(self) -> None:
        """
        SMBIOS Spoofing Handler
        """

        if self.constants.serial_settings == "None":
            return

        if self.model == "MacBookPro9,1":
            logging.info("- Adding AppleMuxControl Override")
            self._set_device_properties(DEFAULT_MXM_GPU_PATH, {"agdpmod": "vit9696"})
            self._install_override_kext("AppleMuxControl", "AMC-Override.kext", self.constants.amc_kext_folder, self.constants.amc_contents_folder)

        if self.model not in model_array.NoAGPMSupport:
            logging.info("- Adding AppleGraphicsPowerManagement Override")
            self._install_override_kext("AppleGraphicsPowerManagement", "AGPM-Override.kext", self.constants.agpm_kext_folder, self.constants.agpm_contents_folder)

        if self.model in model_array.AGDPSupport:
            logging.info("- Adding AppleGraphicsDevicePolicy Override")
            self._install_override_kext("AppleGraphicsDevicePolicy", "AGDP-Override.kext", self.constants.agdp_kext_folder, self.constants.agdp_contents_folder)

        if self.model in model_array.DualGPUPatch:
            logging.info("- Adding dual GPU patch")
            if not self.constants.custom_model and self.computer.dgpu and self.computer.dgpu.pci_path:
                self.gfx0_path = self.computer.dgpu.pci_path
                logging.info(f"- Found GFX0 Device Path: {self.gfx0_path}")
            else:
                if not self.constants.custom_model:
                    logging.info("- Failed to find GFX0 Device path, falling back on known logic")
                self.gfx0_path = DEFAULT_MXM_GPU_PATH

            if self.model in model_array.IntelNvidiaDRM and self.constants.drm_support is True:
                logging.info("- Prioritizing DRM support over Intel QuickSync")
                self._set_device_properties(self.gfx0_path, {"agdpmod": "vit9696", "shikigva": 256})
                self._set_device_properties(IGPU_PATH, _disabled_igpu_properties(include_ioname=True))
            elif self.constants.serial_settings != "None":
                if self.gfx0_path not in self.config["DeviceProperties"]["Add"] or "agdpmod" not in self.config["DeviceProperties"]["Add"][self.gfx0_path]:
                    self._set_device_properties(self.gfx0_path, {"agdpmod": "vit9696"})

        if self.model.startswith("iMac14,1"):
            # Ensure that agdpmod is applied to iMac14,1 with iGPU only.
            self._set_device_properties(IGPU_PATH, {"agdpmod": "vit9696"})

    def _imac_mxm_patching(self) -> None:
        """
        General iMac MXM Handler
        """

        self._backlight_path_detection()
        if self.constants.metal_build is True:
            logging.info("- Adding Metal GPU patches on request")
            if self.constants.imac_vendor == "AMD":
                self._amd_mxm_patch(self.gfx0_path)
            elif self.constants.imac_vendor == "Nvidia":
                if self.constants.imac_model == "Maxwell/Pascal":
                    self._nvidia_web_mxm_patch(self.gfx0_path)
                else:
                    self._nvidia_mxm_patch(self.gfx0_path)
            else:
                logging.info("- Failed to find vendor")
        elif not self.constants.custom_model and self.model in model_array.LegacyGPU and self.computer.dgpu:
            logging.info(f"- Detected dGPU: {utilities.friendly_hex(self.computer.dgpu.vendor_id)}:{utilities.friendly_hex(self.computer.dgpu.device_id)}")
            if self.computer.dgpu.arch in AMD_MXM_ARCHS:
                self._amd_mxm_patch(self.gfx0_path)
            elif self.computer.dgpu.arch == device_probe.NVIDIA.Archs.Kepler:
                self._nvidia_mxm_patch(self.gfx0_path)
            elif self.computer.dgpu.arch in NVIDIA_WEB_MXM_ARCHS:
                self._nvidia_web_mxm_patch(self.gfx0_path)

    def _ioaccel_workaround(self) -> None:
        """
        Miscellaneous IOAccelerator Handler

        When MTL bundles are missing from disk, WindowServer will repeatedly crash.
        """

        if not self.constants.custom_model:
            gpu_archs = [gpu.arch for gpu in self.constants.computer.gpus]
        else:
            if self.model not in smbios_data.smbios_dictionary:
                return
            gpu_archs = smbios_data.smbios_dictionary[self.model]["Stock GPUs"]

        has_kdkless_gpu = False
        has_kdk_gpu = False
        for arch in gpu_archs:
            if arch in [
                device_probe.Intel.Archs.Ivy_Bridge,
                device_probe.Intel.Archs.Haswell,
                device_probe.Intel.Archs.Broadwell,
                device_probe.Intel.Archs.Skylake,
                device_probe.NVIDIA.Archs.Kepler,
            ]:
                has_kdkless_gpu = True

            if arch in [
                device_probe.NVIDIA.Archs.Tesla,
                device_probe.NVIDIA.Archs.Maxwell,
                device_probe.NVIDIA.Archs.Pascal,
                device_probe.AMD.Archs.TeraScale_1,
                device_probe.AMD.Archs.TeraScale_2,
                device_probe.Intel.Archs.Iron_Lake,
                device_probe.Intel.Archs.Sandy_Bridge,
            ]:
                has_kdk_gpu = True

            if arch in AMD_LEGACY_GCN_ARCHS:
                has_kdk_gpu = True

            if arch in AMD_PRE_AVX2_KDK_ARCHS:
                if (
                    self.model == "MacBookPro13,3" or
                    smbios_data.smbios_dictionary[self.model]["CPU Generation"] <= cpu_data.CPUGen.ivy_bridge.value
                ):
                    # MacBookPro13,3 has AVX2.0 however the GPU has an unsupported framebuffer.
                    has_kdk_gpu = True

        if has_kdkless_gpu is True and has_kdk_gpu is False:
            self._enable_kext("KDKlessWorkaround.kext", self.constants.kdkless_version, self.constants.kdkless_path)
            return

        # KDKlessWorkaround supports disabling the native AMD stack on Ventura for
        # pre-AVX2.0 CPUs with Polaris, Vega, or Navi GPUs.
        if smbios_data.smbios_dictionary[self.model]["CPU Generation"] > cpu_data.CPUGen.ivy_bridge.value:
            return
        for arch in gpu_archs:
            if arch in AMD_PRE_AVX2_KDK_ARCHS:
                self._enable_kext("KDKlessWorkaround.kext", self.constants.kdkless_version, self.constants.kdkless_path)
                return
