"""
Headless golden-master matrix for efi_builder.graphics_audio.BuildGraphicsAudio.

The matrix is intentionally independent of macOS and IOKit.  It builds synthetic
hardware probes, runs BuildGraphicsAudio against the stock config.plist template,
and compares SHA-256 digests of the canonical plist bytes and file-copy side
effects with tests/golden/graphics_audio_manifest.json.

Regenerate the manifest only from a known-good implementation:

    python3 tests/graphics_audio_golden.py --update

Run the verification without unittest discovery:

    python3 tests/graphics_audio_golden.py --verify
"""

import argparse
import concurrent.futures
import copy
import hashlib
import importlib
import json
import os
import plistlib
import sys
import types

from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = Path(__file__).parent / "golden" / "graphics_audio_manifest.json.zlib"
NVRAM_GUID = "7C436110-AB2A-4BBB-A880-FE41995C9F82"


def _install_import_stubs() -> None:
    """
    Import the package without application_entry.py or macOS-only frameworks.

    The package's __init__.py imports the wxPython application.  The graphics
    builder itself only needs data classes, so tests use a lightweight package
    module plus inert PyObjC objects.  No probed hardware is used.
    """

    if "opencore_legacy_patcher" not in sys.modules:
        package = types.ModuleType("opencore_legacy_patcher")
        package.__path__ = [str(ROOT / "opencore_legacy_patcher")]
        sys.modules["opencore_legacy_patcher"] = package

    objc = types.ModuleType("objc")
    objc.loadBundleFunctions = lambda *args, **kwargs: None
    objc.loadBundleVariables = lambda *args, **kwargs: None

    corefoundation = types.ModuleType("CoreFoundation")
    corefoundation.CFRelease = lambda value: None
    corefoundation.kCFAllocatorDefault = None

    foundation = types.ModuleType("Foundation")
    foundation.NSBundle = type(
        "NSBundle",
        (),
        {"bundleWithIdentifier_": staticmethod(lambda identifier: None)},
    )

    conversion = types.ModuleType("PyObjCTools.Conversion")
    conversion.pythonCollectionFromPropertyList = lambda value: value
    conversion.propertyListFromPythonCollection = lambda value: value
    pyobjctools = types.ModuleType("PyObjCTools")
    pyobjctools.Conversion = conversion

    sys.modules.setdefault("objc", objc)
    sys.modules.setdefault("CoreFoundation", corefoundation)
    sys.modules.setdefault("Foundation", foundation)
    sys.modules.setdefault("PyObjCTools", pyobjctools)
    sys.modules.setdefault("PyObjCTools.Conversion", conversion)


_install_import_stubs()

constants_module = importlib.import_module("opencore_legacy_patcher.constants")
device_probe = importlib.import_module("opencore_legacy_patcher.detections.device_probe")
graphics_audio = importlib.import_module("opencore_legacy_patcher.efi_builder.graphics_audio")
model_array = importlib.import_module("opencore_legacy_patcher.datasets.model_array")
pci_data = importlib.import_module("opencore_legacy_patcher.datasets.pci_data")
smbios_data = importlib.import_module("opencore_legacy_patcher.datasets.smbios_data")


TEMPLATE_BYTES = (ROOT / "payloads" / "Config" / "config.plist").read_bytes()
TEMPLATE_CONFIG = plistlib.loads(TEMPLATE_BYTES)


@dataclass(frozen=True)
class GpuSpec:
    key: str
    vendor: str
    device_id: int
    unspoofed_device_id: int = 0
    integrated: bool = False


@dataclass(frozen=True)
class MatrixCase:
    case_id: str
    model: str
    gpu_key: str = "stock"
    serial_settings: str = "None"
    custom_model: bool = False
    allow_oc_everywhere: bool = False
    hardware_mode: str = "normal"
    overrides: tuple = field(default_factory=tuple)
    initial_boot_args: str = ""
    second_gpu_key: str = ""


def _first(values: list[int]) -> int:
    return values[0]


AMD_GPU_SPECS = [
    GpuSpec("amd-r500", "AMD", _first(pci_data.amd_ids.r500_ids)),
    GpuSpec("amd-terascale-1", "AMD", _first(pci_data.amd_ids.terascale_1_ids)),
    GpuSpec("amd-terascale-2", "AMD", _first(pci_data.amd_ids.terascale_2_ids)),
    GpuSpec("amd-gcn-7000", "AMD", _first(pci_data.amd_ids.gcn_7000_ids)),
    GpuSpec("amd-gcn-8000", "AMD", _first(pci_data.amd_ids.gcn_8000_ids)),
    GpuSpec("amd-gcn-9000", "AMD", _first(pci_data.amd_ids.gcn_9000_ids)),
    GpuSpec("amd-polaris", "AMD", _first(pci_data.amd_ids.polaris_ids)),
    GpuSpec("amd-polaris-spoof", "AMD", _first(pci_data.amd_ids.polaris_spoof_ids)),
    GpuSpec("amd-vega", "AMD", _first(pci_data.amd_ids.vega_ids)),
    GpuSpec("amd-navi", "AMD", _first(pci_data.amd_ids.navi_ids)),
    GpuSpec("amd-rx5500xt", "AMD", 0x7340),
    GpuSpec("amd-rx6600m", "AMD", 0x73FF),
    GpuSpec("amd-wx3200", "AMD", 0x6981),
    GpuSpec("amd-wx3200-spoofed", "AMD", 0x67FF, unspoofed_device_id=0x6981),
    GpuSpec("amd-unknown", "AMD", 0xFFFF),
]

NVIDIA_GPU_SPECS = [
    GpuSpec("nvidia-curie", "NVIDIA", _first(pci_data.nvidia_ids.curie_ids)),
    GpuSpec("nvidia-tesla", "NVIDIA", _first(pci_data.nvidia_ids.tesla_ids)),
    GpuSpec("nvidia-fermi", "NVIDIA", _first(pci_data.nvidia_ids.fermi_ids)),
    GpuSpec("nvidia-kepler", "NVIDIA", _first(pci_data.nvidia_ids.kepler_ids)),
    GpuSpec("nvidia-maxwell", "NVIDIA", _first(pci_data.nvidia_ids.maxwell_ids)),
    GpuSpec("nvidia-pascal", "NVIDIA", _first(pci_data.nvidia_ids.pascal_ids)),
    GpuSpec("nvidia-unknown", "NVIDIA", 0xFFFF),
]

INTEL_GPU_SPECS = [
    GpuSpec("intel-gma-950", "Intel", _first(pci_data.intel_ids.gma_950_ids), integrated=True),
    GpuSpec("intel-gma-x3100", "Intel", _first(pci_data.intel_ids.gma_x3100_ids), integrated=True),
    GpuSpec("intel-iron-lake", "Intel", _first(pci_data.intel_ids.iron_ids), integrated=True),
    GpuSpec("intel-sandy-bridge", "Intel", _first(pci_data.intel_ids.sandy_ids), integrated=True),
    GpuSpec("intel-ivy-bridge", "Intel", _first(pci_data.intel_ids.ivy_ids), integrated=True),
    GpuSpec("intel-haswell", "Intel", _first(pci_data.intel_ids.haswell_ids), integrated=True),
    GpuSpec("intel-broadwell", "Intel", _first(pci_data.intel_ids.broadwell_ids), integrated=True),
    GpuSpec("intel-skylake", "Intel", _first(pci_data.intel_ids.skylake_ids), integrated=True),
    GpuSpec("intel-kaby-lake", "Intel", _first(pci_data.intel_ids.kaby_lake_ids), integrated=True),
    GpuSpec("intel-coffee-lake", "Intel", _first(pci_data.intel_ids.coffee_lake_ids), integrated=True),
    GpuSpec("intel-comet-lake", "Intel", _first(pci_data.intel_ids.comet_lake_ids), integrated=True),
    GpuSpec("intel-ice-lake", "Intel", _first(pci_data.intel_ids.ice_lake_ids), integrated=True),
    GpuSpec("intel-unknown", "Intel", 0xFFFF, integrated=True),
]

GPU_SPECS = {spec.key: spec for spec in AMD_GPU_SPECS + NVIDIA_GPU_SPECS + INTEL_GPU_SPECS}


def _representative_spec_for_arch(arch) -> GpuSpec:
    for spec in GPU_SPECS.values():
        cls = {"AMD": device_probe.AMD, "NVIDIA": device_probe.NVIDIA, "Intel": device_probe.Intel}[spec.vendor]
        device = _make_gpu(spec, pci_path=None, acpi_path=None)
        if isinstance(arch, cls.Archs) and device.arch == arch:
            return spec
    raise KeyError(f"No representative GPU for {arch}")


def _make_gpu(spec: GpuSpec, pci_path: str | None, acpi_path: str | None, name: str | None = None):
    cls = {"AMD": device_probe.AMD, "NVIDIA": device_probe.NVIDIA, "Intel": device_probe.Intel}[spec.vendor]
    if spec.integrated:
        pci_path = pci_path or "PciRoot(0x0)/Pci(0x2,0x0)"
        name = name or "IGPU"
    else:
        pci_path = pci_path or "PciRoot(0x0)/Pci(0x1,0x0)/Pci(0x0,0x0)"
        name = name or "GFX0"
    return cls(
        vendor_id=cls.VENDOR_ID,
        device_id=spec.device_id,
        class_code=0x030000,
        name=name,
        model=None,
        acpi_path=acpi_path,
        pci_path=pci_path,
        vendor_id_unspoofed=cls.VENDOR_ID,
        device_id_unspoofed=spec.unspoofed_device_id or spec.device_id,
    )


def _hardware_for_case(case: MatrixCase):
    if case.hardware_mode == "none":
        return device_probe.Computer(gpus=[], dgpu=None)

    stock_archs = smbios_data.smbios_dictionary[case.model].get("Stock GPUs", [])
    stock_devices = []
    for arch in stock_archs:
        spec = _representative_spec_for_arch(arch)
        stock_devices.append(_make_gpu(spec, pci_path=None, acpi_path="IOACPIPlane:/stock"))

    if case.gpu_key == "stock":
        devices = stock_devices
    else:
        upgrade_spec = GPU_SPECS[case.gpu_key]
        devices = [device for device in stock_devices if isinstance(device, device_probe.Intel)]
        if upgrade_spec.integrated:
            devices = [_make_gpu(upgrade_spec, pci_path=None, acpi_path="IOACPIPlane:/upgrade")]
        else:
            devices.append(_make_gpu(upgrade_spec, pci_path=None, acpi_path="IOACPIPlane:/upgrade"))

    if case.second_gpu_key:
        second_spec = GPU_SPECS[case.second_gpu_key]
        devices.append(_make_gpu(
            second_spec,
            pci_path="PciRoot(0x0)/Pci(0x4,0x0)/Pci(0x0,0x0)",
            acpi_path="IOACPIPlane:/second-upgrade",
        ))

    if case.hardware_mode in {"missing-acpi", "missing-path", "missing-both"}:
        for device in devices:
            if not isinstance(device, device_probe.Intel):
                if case.hardware_mode in {"missing-acpi", "missing-both"}:
                    device.acpi_path = None
                if case.hardware_mode in {"missing-path", "missing-both"}:
                    device.pci_path = None

    dgpu = next((copy.deepcopy(device) for device in devices if not isinstance(device, device_probe.Intel)), None)

    if case.hardware_mode == "missing-dgpu":
        dgpu = None
    elif case.hardware_mode == "navi-bridge" and dgpu is not None:
        # GFX0 is the root-port device while the probe-visible Navi card sits behind
        # the PCIe bridge.  The final gpus entry is the upgraded card by construction.
        devices[-1].pci_path = dgpu.pci_path + "/Pci(0x0,0x0)/Pci(0x0,0x0)"

    return device_probe.Computer(gpus=devices, dgpu=dgpu)


def _prepared_config() -> dict:
    config = copy.deepcopy(TEMPLATE_CONFIG)

    # Match the state build.py establishes immediately before invoking
    # BuildGraphicsAudio: Lilu is enabled and the Sequoia Lilu beta boot-arg is present.
    for kext in config["Kernel"]["Add"]:
        if kext["BundlePath"] == "Lilu.kext":
            kext["Enabled"] = True
            break
    config["Kernel"]["Quirks"]["DisableLinkeditJettison"] = True
    config["NVRAM"]["Add"][NVRAM_GUID]["boot-args"] += " -lilubetaall"
    return config


def run_case(case: MatrixCase) -> dict:
    constants = constants_module.Constants()
    constants.computer = _hardware_for_case(case)
    constants.custom_model = case.model if case.custom_model else None
    constants.serial_settings = case.serial_settings
    constants.allow_oc_everywhere = case.allow_oc_everywhere

    for key, value in case.overrides:
        setattr(constants, key, value)

    config = _prepared_config()
    if case.initial_boot_args:
        config["NVRAM"]["Add"][NVRAM_GUID]["boot-args"] += f" {case.initial_boot_args}"

    copies = []

    def record_copy(source, destination):
        copies.append([str(source), str(destination)])
        return str(destination)

    def record_mkdir(path, *args, **kwargs):
        return None

    error = ""
    with patch("shutil.copy", record_copy), patch.object(Path, "mkdir", record_mkdir):
        try:
            graphics_audio.BuildGraphicsAudio(case.model, constants, config)
        except Exception as exception:  # Golden master records partial-output failures too.
            error = f"{type(exception).__name__}: {exception}"

    config_bytes = plistlib.dumps(config, sort_keys=True)
    operations_bytes = json.dumps(copies, separators=(",", ":"), sort_keys=True).encode()
    combined = b"\n".join([
        config_bytes,
        operations_bytes,
        error.encode(),
    ])
    return {
        "id": case.case_id,
        "sha256": hashlib.sha256(combined).hexdigest(),
        "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
        "operations_sha256": hashlib.sha256(operations_bytes).hexdigest(),
        "error": error,
    }


def _iter_model_smbios_cases():
    for model in model_array.SupportedSMBIOS:
        for serial_settings in ["None", "Minimal", "Moderate", "Advanced"]:
            for custom_model in [False, True]:
                for allow_oc_everywhere in [False, True]:
                    for set_alc_usage in [False, True]:
                        yield MatrixCase(
                            case_id=(
                                f"model-smbios/{model}/serial-{serial_settings}"
                                f"/custom-{int(custom_model)}/oc-everywhere-{int(allow_oc_everywhere)}"
                                f"/alc-{int(set_alc_usage)}"
                            ),
                            model=model,
                            serial_settings=serial_settings,
                            custom_model=custom_model,
                            allow_oc_everywhere=allow_oc_everywhere,
                            overrides=(("set_alc_usage", set_alc_usage),),
                        )


def _iter_gpu_cases():
    for model in model_array.SupportedSMBIOS:
        for gpu_key in GPU_SPECS:
            yield MatrixCase(
                case_id=f"gpu/{model}/{gpu_key}",
                model=model,
                gpu_key=gpu_key,
            )

    for model in model_array.MacPro:
        if model not in smbios_data.smbios_dictionary:
            continue
        for gpu_key in ["amd-polaris", "amd-navi", "nvidia-tesla", "nvidia-kepler", "nvidia-maxwell", "nvidia-pascal"]:
            for hardware_mode in ["missing-acpi", "missing-path", "missing-both"]:
                for force_nv_web in [False, True]:
                    yield MatrixCase(
                        case_id=f"gpu-path/{model}/{gpu_key}/{hardware_mode}/force-web-{int(force_nv_web)}",
                        model=model,
                        gpu_key=gpu_key,
                        hardware_mode=hardware_mode,
                        overrides=(("force_nv_web", force_nv_web),),
                    )


def _iter_feature_override_cases():
    feature_models = [
        "MacBookPro8,2",
        "MacBookPro8,3",
        "MacBookPro9,1",
        "iMac9,1",
        "iMac12,2",
        "iMac14,2",
        "MacPro5,1",
        "Xserve3,1",
    ]
    flags = [
        "software_demux",
        "dGPU_switch",
        "force_output_support",
        "amd_gop_injection",
        "nvidia_kepler_gop_injection",
        "drm_support",
        "force_nv_web",
    ]
    for model in feature_models:
        for bits in range(1 << len(flags)):
            overrides = tuple((flag, bool(bits & (1 << index))) for index, flag in enumerate(flags))
            yield MatrixCase(
                case_id=f"feature-overrides/{model}/{bits:02x}",
                model=model,
                overrides=overrides,
            )


def _iter_automatic_mxm_cases():
    socketed_imacs = ["iMac9,1", "iMac10,1", "iMac11,1", "iMac11,2", "iMac11,3", "iMac12,1", "iMac12,2"]
    upgrade_gpus = [
        "amd-gcn-7000",
        "amd-polaris",
        "amd-navi",
        "amd-rx5500xt",
        "amd-rx6600m",
        "amd-wx3200-spoofed",
        "nvidia-kepler",
        "nvidia-maxwell",
        "nvidia-pascal",
    ]
    for model in socketed_imacs:
        for gpu_key in upgrade_gpus:
            for serial_settings in ["None", "Minimal"]:
                for drm_support in [False, True]:
                    yield MatrixCase(
                        case_id=f"automatic-mxm/{model}/{gpu_key}/serial-{serial_settings}/drm-{int(drm_support)}",
                        model=model,
                        gpu_key=gpu_key,
                        serial_settings=serial_settings,
                        overrides=(("drm_support", drm_support),),
                    )


def _iter_manual_mxm_cases():
    manual_gpus = [
        ("AMD", "Polaris"),
        ("AMD", "GCN"),
        ("AMD", "Lexa"),
        ("AMD", "Navi"),
        ("AMD", "RDNA2"),
        ("Nvidia", "Kepler"),
        ("Nvidia", "Maxwell/Pascal"),
        ("Nvidia", "GT"),
    ]
    socketed_imacs = ["iMac9,1", "iMac10,1", "iMac11,1", "iMac11,2", "iMac11,3", "iMac12,1", "iMac12,2"]
    for model in socketed_imacs:
        for vendor, gpu_model in manual_gpus:
            for serial_settings in ["None", "Minimal", "Moderate", "Advanced"]:
                yield MatrixCase(
                    case_id=f"manual-mxm-external/{model}/{vendor}-{gpu_model.replace('/', '-')}/serial-{serial_settings}",
                    model=model,
                    gpu_key="amd-navi",
                    serial_settings=serial_settings,
                    custom_model=True,
                    overrides=(
                        ("metal_build", True),
                        ("imac_vendor", vendor),
                        ("imac_model", gpu_model),
                    ),
                )

            # Local manual overrides are valid hardware states as well.  The original
            # iMac11,2 GCN/Lexa implementation has no second root-port entry when not
            # building externally, so those two inconsistent inputs are outside the matrix.
            if not (model == "iMac11,2" and gpu_model in {"GCN", "Lexa"}):
                yield MatrixCase(
                    case_id=f"manual-mxm-local/{model}/{vendor}-{gpu_model.replace('/', '-')}",
                    model=model,
                    gpu_key="amd-navi",
                    overrides=(
                        ("metal_build", True),
                        ("imac_vendor", vendor),
                        ("imac_model", gpu_model),
                    ),
                )


def _iter_special_cases():
    models = ["iMac9,1", "iMac11,2", "iMac12,2", "MacPro5,1", "MacBookPro8,2"]
    for model in models:
        yield MatrixCase(case_id=f"special/{model}/no-gpus", model=model, hardware_mode="none")
        yield MatrixCase(case_id=f"special/{model}/missing-dgpu-navi", model=model, gpu_key="amd-navi", hardware_mode="missing-dgpu")

    for boot_args in ["radbklmax=50", "radbklmax=75"]:
        yield MatrixCase(
            case_id=f"special/iMac12,2/navi-existing-{boot_args}",
            model="iMac12,2",
            gpu_key="amd-navi",
            initial_boot_args=boot_args,
        )

    for gpu_key in ["amd-navi", "amd-rx5500xt", "amd-rx6600m"]:
        yield MatrixCase(
            case_id=f"special/iMac12,2/{gpu_key}-pcie-bridge",
            model="iMac12,2",
            gpu_key=gpu_key,
            hardware_mode="navi-bridge",
        )

    for gpu_key in ["nvidia-fermi", "nvidia-maxwell", "nvidia-pascal"]:
        # Missing PCI paths cannot form a valid DeviceProperties key once the MXM
        # patch runs, so only the missing-ACPI fallback remains a valid config case.
        for hardware_mode in ["missing-acpi"]:
            yield MatrixCase(
                case_id=f"special/iMac12,2/{gpu_key}-{hardware_mode}",
                model="iMac12,2",
                gpu_key=gpu_key,
                hardware_mode=hardware_mode,
            )

    for hardware_mode in ["normal", "missing-acpi", "missing-path"]:
        yield MatrixCase(
            case_id=f"special/MacPro5,1/mixed-amd-nvidia-{hardware_mode}",
            model="MacPro5,1",
            gpu_key="amd-polaris",
            second_gpu_key="nvidia-maxwell",
            hardware_mode=hardware_mode,
        )

    yield MatrixCase(
        case_id="special/iMac12,2/rx5500xt",
        model="iMac12,2",
        gpu_key="amd-rx5500xt",
    )
    yield MatrixCase(
        case_id="special/iMac12,2/rx6600m",
        model="iMac12,2",
        gpu_key="amd-rx6600m",
    )
    yield MatrixCase(
        case_id="special/iMac12,2/wx3200-spoofed",
        model="iMac12,2",
        gpu_key="amd-wx3200-spoofed",
    )


def iter_cases():
    yield from _iter_model_smbios_cases()
    yield from _iter_gpu_cases()
    yield from _iter_feature_override_cases()
    yield from _iter_automatic_mxm_cases()
    yield from _iter_manual_mxm_cases()
    yield from _iter_special_cases()


def _worker_count() -> int:
    configured = os.environ.get("GRAPHICS_AUDIO_GOLDEN_WORKERS")
    if configured is not None:
        return max(1, int(configured))
    return min(8, os.cpu_count() or 1)


def run_matrix(workers: int | None = None) -> list[dict]:
    cases = list(iter_cases())
    workers = _worker_count() if workers is None else workers
    if workers == 1:
        return [run_case(case) for case in cases]
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(run_case, cases, chunksize=32))


def load_manifest() -> dict:
    import zlib
    return json.loads(zlib.decompress(MANIFEST_PATH.read_bytes()))


def write_manifest(results: list[dict]) -> None:
    errors = [result for result in results if result["error"]]
    if errors:
        formatted = "\n".join(f"  {result['id']}: {result['error']}" for result in errors[:20])
        raise RuntimeError(f"Golden generation hit {len(errors)} case errors:\n{formatted}")
    payload = {
        "format": 1,
        "case_count": len(results),
        "cases": results,
    }
    import zlib
    MANIFEST_PATH.write_bytes(zlib.compress(json.dumps(payload, indent=2).encode() + b"\n", 9))


def verify_matrix() -> tuple[int, list[str]]:
    expected_cases = load_manifest()["cases"]
    expected_by_id = {case["id"]: case for case in expected_cases}
    failures = []
    actual_cases = run_matrix()
    count = 0
    for actual in actual_cases:
        count += 1
        expected = expected_by_id.get(actual["id"])
        if expected is None:
            failures.append(f"{actual['id']}: missing golden entry")
            continue
        for key in ["sha256", "config_sha256", "operations_sha256", "error"]:
            if actual[key] != expected[key]:
                failures.append(f"{actual['id']}: {key} differs")
                break
    if count != len(expected_cases):
        failures.append(f"case count differs: expected {len(expected_cases)}, got {count}")
    return count, failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="regenerate the golden digest manifest")
    parser.add_argument("--verify", action="store_true", help="verify the current implementation")
    args = parser.parse_args()

    if args.update:
        results = run_matrix()
        write_manifest(results)
        print(f"Wrote {len(results)} golden cases to {MANIFEST_PATH}")
        return 0

    count, failures = verify_matrix()
    if failures:
        print(f"Graphics/audio golden matrix failed ({len(failures)} failures in {count} cases)")
        for failure in failures[:50]:
            print(f"- {failure}")
        return 1
    print(f"Graphics/audio golden matrix passed: {count} cases byte-identical")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
