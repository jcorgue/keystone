"""
Suite of tests for the disk plans built by `Plan`: partitions, encryption, mounts and LVM volumes.
"""

from itertools import pairwise, product
from typing import Any

import pytest

from keystone import plan as plan_module
from keystone.plan import Plan
from tests.fixtures import DISK, GIB, MACHINE_CONFIG, MIB, NVME_DISK

# The plans cover every layout, standard with encryption and swap included: that it can't hibernate is the contract's
# warning, tested in `test_contract_models`
pytestmark = pytest.mark.filterwarnings("ignore::keystone.exceptions.UnableToHibernate")

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def make_plan(secrets_env, make_install, make_system, system_data):
    """
    Factory that builds a `Plan` for the given layout on the mocked live system.
    """

    def _make(
        partitions: dict[str, str],
        layout: str = "standard",
        encrypted: bool = False,
        efi: bool = True,
        disk: str = DISK,
        usable_bytes: int = 100 * GIB,
        lvm_config: dict[str, str] | None = None,
    ) -> Plan:
        secrets_env.is_boot_efi.return_value = efi
        secrets_env.disk_usable_space.return_value = usable_bytes
        install_data: dict[str, Any] = {
            "storage": {
                "disk": disk,
                "layout": layout,
                "partitions": partitions,
                "encryption": {"enabled": encrypted},
                "lvm_config": lvm_config or {},
            },
        }
        return Plan(make_install(install_data), make_system(system_data), MACHINE_CONFIG)

    return _make


@pytest.fixture
def all_partitions() -> dict[str, str]:
    """
    Every partition, with home taking the rest of the disk.
    """
    return {"boot": "512 MiB", "swap": "4 GiB", "root": "40 GiB", "var": "10 GiB", "home": "100%FREE"}


_LAYOUTS = list(product(["standard", "lvm"], [False, True], [False, True]))
"""Every (layout, encrypted, efi) combination."""


def _names(plan: Plan) -> list[str]:
    return [p["name"] for p in plan.ansible_vars["partition_plan"]]


# ----------------------
# Tests - helpers
# ----------------------


@pytest.mark.parametrize(
    "device, number, expected",
    [
        ("/dev/vda", 1, "/dev/vda1"),
        ("/dev/sda", 12, "/dev/sda12"),
        ("/dev/nvme0n1", 1, "/dev/nvme0n1p1"),
        ("/dev/mmcblk0", 2, "/dev/mmcblk0p2"),
        ("/dev/loop0", 3, "/dev/loop0p3"),
    ],
)
def test_partition_device_name(device, number, expected):
    """
    Test that disks whose name ends in a digit get a "p" before the partition number.
    """
    assert plan_module._partition_device_name(device, number) == expected


@pytest.mark.parametrize(
    "vg, lv, expected",
    [
        ("vg0", "lv_root", "/dev/mapper/vg0-lv_root"),
        ("vg-main", "root", "/dev/mapper/vg--main-root"),
        ("vg", "lv-home-2", "/dev/mapper/vg-lv--home--2"),
    ],
)
def test_lvm_device_name(vg, lv, expected):
    """
    Test that hyphens inside VG and LV names are doubled, as device-mapper does.
    """
    assert plan_module._lvm_device_name(vg, lv) == expected


@pytest.mark.parametrize("name, expected", [("root", "/mnt"), ("boot", "/mnt/boot"), ("home", "/mnt/home")])
def test_mount_path(name, expected):
    """
    Test that root mounts on the system root and the rest under it.
    """
    assert plan_module._mount_path(name) == expected


@pytest.mark.parametrize("x, expected", [(0, 0), (3, 0), (4, 4), (7, 4), (40960, 40960), (40963, 40960)])
def test_align_down(x, expected):
    """
    Test that sizes round down to a multiple of the PE size.
    """
    assert plan_module._align_down(x, 4) == expected


def test_encrypted_names():
    """
    Test the LUKS container name and its device-mapper path.
    """
    assert plan_module._encrypted_container_name("root") == "crypt_root"
    assert plan_module._encrypted_device_name("home") == "/dev/mapper/crypt_home"


# ----------------------
# Tests - partition plan
# ----------------------


def test_standard_partition_plan(make_plan, all_partitions):
    """
    Test the full partition plan of a standard layout: order, numbering, devices, contiguous MiB bounds and flags.
    """
    plan = make_plan(all_partitions)
    home_mib = 100 * 1024 - 512 - 4096 - 40960 - 10240

    assert plan.ansible_vars["partition_plan"] == [
        {
            "number": 1,
            "device": "/dev/vda1",
            "active_device": "/dev/vda1",
            "mount_path": "/mnt/boot",
            "part_start": 1,
            "part_end": 513,
            "label": "gpt",
            "name": "boot",
            "flags": ["esp"],
        },
        {
            "number": 2,
            "device": "/dev/vda2",
            "active_device": "/dev/vda2",
            "mount_path": "/mnt/swap",
            "part_start": 513,
            "part_end": 4609,
            "label": "gpt",
            "name": "swap",
            "flags": [],
        },
        {
            "number": 3,
            "device": "/dev/vda3",
            "active_device": "/dev/vda3",
            "mount_path": "/mnt",
            "part_start": 4609,
            "part_end": 45569,
            "label": "gpt",
            "name": "root",
            "flags": [],
        },
        {
            "number": 4,
            "device": "/dev/vda4",
            "active_device": "/dev/vda4",
            "mount_path": "/mnt/var",
            "part_start": 45569,
            "part_end": 55809,
            "label": "gpt",
            "name": "var",
            "flags": [],
        },
        {
            "number": 5,
            "device": "/dev/vda5",
            "active_device": "/dev/vda5",
            "mount_path": "/mnt/home",
            "part_start": 55809,
            "part_end": 55809 + home_mib,
            "label": "gpt",
            "name": "home",
            "flags": [],
        },
    ]


def test_partition_order_follows_model(make_plan):
    """
    Test that partitions follow the contract's field order (boot, swap, root, var, home), not the YAML order.
    """
    plan = make_plan({"home": "10 GiB", "root": "40 GiB", "var": "5 GiB", "swap": "1 GiB", "boot": "512 MiB"})
    assert _names(plan) == ["boot", "swap", "root", "var", "home"]


@pytest.mark.parametrize("layout, encrypted, efi", _LAYOUTS)
def test_partitions_are_contiguous_from_1_mib(make_plan, all_partitions, layout, encrypted, efi):
    """
    Test that the first partition starts at 1 MiB and every partition starts where the previous one ends.
    """
    partitions = make_plan(all_partitions, layout, encrypted, efi).ansible_vars["partition_plan"]

    assert partitions[0]["part_start"] == 1
    for previous, current in pairwise(partitions):
        assert current["part_start"] == previous["part_end"]
    assert [p["number"] for p in partitions] == list(range(1, len(partitions) + 1))


@pytest.mark.parametrize(
    "layout, encrypted, in_partition_reserve_mib",
    [("standard", False, 0), ("standard", True, 0), ("lvm", False, 4), ("lvm", True, 4 + 16)],
)
def test_rest_of_disk_fills_usable_space(make_plan, all_partitions, layout, encrypted, in_partition_reserve_mib):
    """
    Test that with a "100%FREE" partition, the table ends exactly where the usable space (plus the reserves that
    live inside the LVM partition) ends: nothing is wasted and nothing overflows.
    """
    usable_bytes = 100 * GIB - (2 + in_partition_reserve_mib) * MIB  # What probe reports for this layout
    partitions = make_plan(all_partitions, layout, encrypted, usable_bytes=usable_bytes).ansible_vars["partition_plan"]

    assert partitions[-1]["part_end"] == 1 + usable_bytes // MIB + in_partition_reserve_mib
    assert partitions[-1]["part_end"] == 100 * 1024 - 1  # Leaves the last MiB for the GPT backup


def test_rest_of_disk_rounds_down_to_mib(make_plan):
    """
    Test that a remainder that isn't a whole MiB is rounded down.
    """
    plan = make_plan({"boot": "512 MiB", "root": "100%FREE"}, usable_bytes=20 * GIB + MIB - 1)
    root = plan.ansible_vars["partition_plan"][1]
    assert root["part_end"] - root["part_start"] == 20 * 1024 - 512


@pytest.mark.parametrize("partition", ["swap", "root", "var", "home"])
def test_rest_of_disk_any_partition(make_plan, partition):
    """
    Test that whichever partition takes the rest of the disk gets exactly what the fixed ones leave.
    """
    partitions = {"boot": "512 MiB", "swap": "1 GiB", "root": "20 GiB", "var": "2 GiB", "home": "1 GiB"}
    partitions[partition] = "100%FREE"
    fixed_mib = sum({"boot": 512, "swap": 1024, "root": 20480, "var": 2048, "home": 1024}[n] for n in partitions)
    fixed_mib -= {"swap": 1024, "root": 20480, "var": 2048, "home": 1024}[partition]

    entries = {p["name"]: p for p in make_plan(partitions).ansible_vars["partition_plan"]}
    size = entries[partition]["part_end"] - entries[partition]["part_start"]
    assert size == 100 * 1024 - fixed_mib


@pytest.mark.parametrize("efi, label, boot_flags", [(True, "gpt", ["esp"]), (False, "msdos", ["boot"])])
def test_boot_mode_label_and_flags(make_plan, all_partitions, efi, label, boot_flags):
    """
    Test that UEFI uses a GPT table with an ESP, and BIOS an msdos table with a bootable flag.
    """
    partitions = make_plan(all_partitions, efi=efi).ansible_vars["partition_plan"]

    assert {p["label"] for p in partitions} == {label}
    assert partitions[0]["flags"] == boot_flags
    assert all(p["flags"] == [] for p in partitions[1:])


def test_nvme_device_names(make_plan, all_partitions):
    """
    Test that partitions of an NVMe disk use the "p" suffix.
    """
    partitions = make_plan(all_partitions, disk=NVME_DISK).ansible_vars["partition_plan"]
    assert [p["device"] for p in partitions] == [f"{NVME_DISK}p{n}" for n in range(1, 6)]


@pytest.mark.parametrize("encrypted", [False, True])
def test_device_names_of_disk_given_by_link(make_plan, secrets_env, all_partitions, encrypted):
    """
    Test that the partitions of a disk given by a link are named after the kernel's path of the disk: a by-id link
    names its partitions `<link>-partN`, and one ending in a digit would get a wrong "p" suffix.
    """
    link = "/dev/disk/by-id/nvme-Force_MP510_2008"
    secrets_env.disk_kernel_path.side_effect = lambda device: NVME_DISK if device == link else device

    partitions = make_plan(all_partitions, disk=link, encrypted=encrypted).ansible_vars["partition_plan"]

    assert [p["device"] for p in partitions] == [f"{NVME_DISK}p{n}" for n in range(1, 6)]
    assert partitions[0]["active_device"] == f"{NVME_DISK}p1"


def test_optional_partitions_omitted(make_plan):
    """
    Test that unset optional partitions don't appear in the plan.
    """
    assert _names(make_plan({"boot": "512 MiB", "root": "40 GiB"})) == ["boot", "root"]


# ----------------------
# Tests - LVM
# ----------------------


@pytest.mark.parametrize(
    "encrypted, pv_extra_mib",
    [(False, 4), (True, 4 + 16)],
)
def test_lvm_partition_plan(make_plan, all_partitions, encrypted, pv_extra_mib):
    """
    Test that swap, root, var and home collapse into one LVM partition sized for them plus one PE (and the LUKS
    header): only boot stays a partition of its own.
    """
    partitions = make_plan(all_partitions, "lvm", encrypted).ansible_vars["partition_plan"]
    lvm_members_mib = 100 * 1024 - 512

    assert [p["name"] for p in partitions] == ["boot", "lvm_pv"]
    pv = partitions[1]
    assert pv["flags"] == ["lvm"]
    assert pv["device"] == "/dev/vda2"
    assert pv["part_end"] - pv["part_start"] == lvm_members_mib + pv_extra_mib


@pytest.mark.parametrize("partitions", [{"boot": "512 MiB", "root": "40 GiB"}, {"boot": "512 MiB", "root": "100%FREE"}])
def test_lvm_root_only(make_plan, partitions):
    """
    Test that an LVM layout with only root still gets an LVM partition and a single LV.
    """
    plan = make_plan(partitions, "lvm")

    assert _names(plan) == ["boot", "lvm_pv"]
    assert [lv["lv"] for lv in plan.ansible_vars["lvm_volumes_plan"]] == ["lv_root"]


def test_lvm_volumes_plan(make_plan, all_partitions):
    """
    Test that each LV is sized like its partition, rounded down to the PE size, in root/var/home/swap order.
    """
    plan = make_plan(all_partitions, "lvm", usable_bytes=100 * GIB - 6 * MIB + 3 * MIB)
    home_mib = (100 * GIB - 3 * MIB) // MIB - 512 - 4096 - 40960 - 10240

    assert plan.ansible_vars["lvm_volumes_plan"] == [
        {"lv": "lv_root", "size": 40960},
        {"lv": "lv_var", "size": 10240},
        {"lv": "lv_home", "size": home_mib - home_mib % 4},
        {"lv": "lv_swap", "size": 4096},
    ]
    assert all(lv["size"] % plan.ansible_vars["lvm_pesize"] == 0 for lv in plan.ansible_vars["lvm_volumes_plan"])


def test_lvm_volumes_fit_in_pv(make_plan, all_partitions):
    """
    Test that the LVs, plus one PE for metadata, fit inside the LVM partition.
    """
    plan = make_plan(all_partitions, "lvm")
    pv = plan.ansible_vars["partition_plan"][-1]

    lv_total = sum(lv["size"] for lv in plan.ansible_vars["lvm_volumes_plan"])
    assert lv_total + plan.ansible_vars["lvm_pesize"] <= pv["part_end"] - pv["part_start"]


def test_lvm_custom_names(make_plan, all_partitions):
    """
    Test that custom VG and LV names reach the volume and mount plans and the swap device, with hyphens escaped in
    device paths.
    """
    lvm_config = {
        "vg_name": "vg-main",
        "lv_root_name": "root",
        "lv_var_name": "var",
        "lv_home_name": "home",
        "lv_swap_name": "swap",
    }
    plan = make_plan(all_partitions, "lvm", lvm_config=lvm_config)

    assert [lv["lv"] for lv in plan.ansible_vars["lvm_volumes_plan"]] == ["root", "var", "home", "swap"]
    assert plan.ansible_vars["swap_device"] == "/dev/mapper/vg--main-swap"
    assert {m["src"] for m in plan.ansible_vars["mount_plan"]} >= {
        "/dev/mapper/vg--main-root",
        "/dev/mapper/vg--main-var",
        "/dev/mapper/vg--main-home",
    }


@pytest.mark.parametrize("encrypted, pv_device", [(False, "/dev/vda2"), (True, "/dev/mapper/crypt_lvm_pv")])
def test_lvm_pv_device(make_plan, all_partitions, encrypted, pv_device):
    """
    Test that the PV is created on the raw partition, or on the opened LUKS container when encrypted.
    """
    plan = make_plan(all_partitions, "lvm", encrypted)
    assert plan.ansible_vars["lvm_pv_device"] == pv_device


def test_lvm_vars_only_with_lvm(make_plan, all_partitions):
    """
    Test that the LVM variables are only present for the LVM layout.
    """
    standard = make_plan(all_partitions).ansible_vars
    lvm = make_plan(all_partitions, "lvm").ansible_vars

    assert standard["lvm_enabled"] is False
    assert not {"lvm_pesize", "lvm_volumes_plan", "lvm_pv_device"} & standard.keys()
    assert lvm["lvm_enabled"] is True
    assert lvm["lvm_pesize"] == 4


# ----------------------
# Tests - encryption
# ----------------------


@pytest.mark.parametrize(
    "layout, containers",
    [
        (
            "standard",
            [
                {"device": "/dev/vda2", "name": "crypt_swap"},
                {"device": "/dev/vda3", "name": "crypt_root"},
                {"device": "/dev/vda4", "name": "crypt_var"},
                {"device": "/dev/vda5", "name": "crypt_home"},
            ],
        ),
        ("lvm", [{"device": "/dev/vda2", "name": "crypt_lvm_pv"}]),
    ],
)
def test_encryption_plan(make_plan, all_partitions, layout, containers):
    """
    Test which LUKS containers each layout creates: in the standard layout, every partition except boot gets its own,
    swap included; in the LVM layout, only the LVM partition is encrypted, and with it every LV, swap included.
    """
    plan = make_plan(all_partitions, layout, encrypted=True)
    assert plan.ansible_vars["encryption_plan"] == containers


def test_encrypted_active_devices(make_plan, all_partitions):
    """
    Test that encrypted partitions, swap included, are used through their mapper device, while boot stays raw.
    """
    partitions = make_plan(all_partitions, encrypted=True).ansible_vars["partition_plan"]

    assert [p["active_device"] for p in partitions] == [
        "/dev/vda1",
        "/dev/mapper/crypt_swap",
        "/dev/mapper/crypt_root",
        "/dev/mapper/crypt_var",
        "/dev/mapper/crypt_home",
    ]


@pytest.mark.parametrize(
    "layout, expected",
    [
        (
            "standard",
            {
                "physical_device": "/dev/vda3",
                "logical_device": "/dev/mapper/crypt_root",
                "container_name": "crypt_root",
            },
        ),
        (
            "lvm",
            {
                "physical_device": "/dev/vda2",
                "logical_device": "/dev/mapper/vg0-lv_root",
                "container_name": "crypt_lvm_pv",
            },
        ),
    ],
)
def test_encryption_root_device(make_plan, all_partitions, layout, expected):
    """
    Test the root device the kernel parameters point to: its physical partition, mapper device and container name.
    """
    plan = make_plan(all_partitions, layout, encrypted=True)
    assert plan.ansible_vars["encryption_root_device"] == expected


@pytest.mark.parametrize(
    "layout, containers",
    [
        (
            "standard",
            [
                {"device": "/dev/vda2", "name": "crypt_swap"},
                {"device": "/dev/vda4", "name": "crypt_var"},
                {"device": "/dev/vda5", "name": "crypt_home"},
            ],
        ),
        ("lvm", []),  # The only container holds root
    ],
)
def test_non_root_encryption_plan(make_plan, all_partitions, layout, containers):
    """
    Test that the containers unlocked from crypttab are every encrypted one except the root's.
    """
    plan = make_plan(all_partitions, layout, encrypted=True)
    assert plan.ansible_vars["non_root_encryption_plan"] == containers


def test_encryption_vars_only_when_encrypted(make_plan, all_partitions):
    """
    Test that the encryption variables are only present when encryption is enabled, except the containers crypttab
    unlocks: always present, empty without encryption, so `pacstrap` can test its length.
    """
    ansible_vars = make_plan(all_partitions).ansible_vars

    assert not {"encryption_plan", "encryption_root_device"} & ansible_vars.keys()
    assert ansible_vars["non_root_encryption_plan"] == []


# ----------------------
# Tests - mount plan
# ----------------------


@pytest.mark.parametrize("encrypted", [False, True])
def test_standard_mount_plan(make_plan, all_partitions, encrypted):
    """
    Test that the standard layout mounts every partition but swap, root first, from its active device.
    """
    plan = make_plan(all_partitions, encrypted=encrypted)
    if encrypted:
        root, var, home = "/dev/mapper/crypt_root", "/dev/mapper/crypt_var", "/dev/mapper/crypt_home"
    else:
        root, var, home = "/dev/vda3", "/dev/vda4", "/dev/vda5"

    assert plan.ansible_vars["mount_plan"] == [
        {"path": "/mnt", "src": root, "fstype": "ext4"},
        {"path": "/mnt/var", "src": var, "fstype": "ext4"},
        {"path": "/mnt/boot", "src": "/dev/vda1", "fstype": "vfat"},
        {"path": "/mnt/home", "src": home, "fstype": "ext4"},
    ]


@pytest.mark.parametrize("encrypted", [False, True])
def test_lvm_mount_plan(make_plan, all_partitions, encrypted):
    """
    Test that the LVM layout mounts the LVs but swap, and the raw boot partition, never the LVM partition itself.
    """
    plan = make_plan(all_partitions, "lvm", encrypted)

    assert plan.ansible_vars["mount_plan"] == [
        {"path": "/mnt", "src": "/dev/mapper/vg0-lv_root", "fstype": "ext4"},
        {"path": "/mnt/var", "src": "/dev/mapper/vg0-lv_var", "fstype": "ext4"},
        {"path": "/mnt/home", "src": "/dev/mapper/vg0-lv_home", "fstype": "ext4"},
        {"path": "/mnt/boot", "src": "/dev/vda1", "fstype": "vfat"},
    ]


@pytest.mark.parametrize("layout, encrypted, efi", _LAYOUTS)
def test_mount_plan_parents_first(make_plan, all_partitions, layout, encrypted, efi):
    """
    Test that root is always mounted first, so nested mount points exist when they're mounted.
    """
    mounts = make_plan(all_partitions, layout, encrypted, efi).ansible_vars["mount_plan"]

    assert mounts[0]["path"] == "/mnt"
    assert [len(m["path"]) for m in mounts] == sorted(len(m["path"]) for m in mounts)


@pytest.mark.parametrize(
    "layout, encrypted, expected",
    [
        ("standard", False, "/dev/vda2"),
        ("standard", True, "/dev/mapper/crypt_swap"),
        ("lvm", False, "/dev/mapper/vg0-lv_swap"),
        ("lvm", True, "/dev/mapper/vg0-lv_swap"),
    ],
)
def test_swap_device(make_plan, all_partitions, layout, encrypted, expected):
    """
    Test that swap is created on its partition, on its LUKS mapping when encrypted, or on its LV in the LVM layout,
    which is encrypted along with the PV.
    """
    assert make_plan(all_partitions, layout, encrypted).ansible_vars["swap_device"] == expected


@pytest.mark.parametrize("layout, encrypted", product(["standard", "lvm"], [False, True]))
def test_no_swap_device(make_plan, layout, encrypted):
    """
    Test that without swap in the config there is no swap device, in either layout.
    """
    plan = make_plan({"boot": "512 MiB", "root": "40 GiB"}, layout, encrypted)

    assert plan.ansible_vars["swap_device"] is None
    assert "lv_swap" not in [lv["lv"] for lv in plan.ansible_vars.get("lvm_volumes_plan", [])]
