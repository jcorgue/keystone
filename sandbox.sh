#!/usr/bin/env bash
# Script to run a headless virtual machine for testing purposes

set -euo pipefail

# Paths
TEST_ENV_DIR="${PWD}/.test_environment"
VDA="${TEST_ENV_DIR}/arch.qcow2"
ISO="${TEST_ENV_DIR}/arch.iso"

# Firmware settings
UEFI_FIRMWARE_CODE="/usr/share/ovmf/x64/OVMF_CODE.4m.fd"
UEFI_FIRMWARE_VARS_TEMPLATE="/usr/share/ovmf/x64/OVMF_VARS.4m.fd"
UEFI_FIRMWARE_VARS="${TEST_ENV_DIR}/OVMF_VARS.fd"
BIOS_FIRMWARE_FILE="/usr/share/qemu/bios-256k.bin"

# Machine specs
CORES=4
MEM="8G"
BOOT_TYPE="c"                    # internal qemu -boot order value ('c'=disk, 'd'=cdrom)
DEFAULT_VDA_SIZE="40G"
VDA_SIZE="${DEFAULT_VDA_SIZE}"
BOOT_MODE="bios"                 # BIOS is the default boot mode
BOOT_MODE_EXPLICIT=0             # tracks whether --uefi/--bios was passed, to catch conflicts
RESET_DISK=0

usage() {
  cat <<EOF
usage: $0 [--reset-disk] [--from cd|disk] [--disk-size SIZE] [--uefi|--bios] [--help]

  --reset-disk           Delete the virtual disk and recreate it.
  --from cd|disk         Boot from 'cd' (the ISO) or 'disk' (the qcow2 image). Default is disk.
  --disk-size SIZE       Set the virtual disk size (e.g. 60G). Default is ${DEFAULT_VDA_SIZE}.
  --uefi                 Set the boot mode to UEFI.
  --bios                 Set the boot mode to BIOS.
  --help                 Display this help message.
EOF
  exit 0
}

resolve_boot_type() {
# Translates the user-facing --from value into the letter qemu's -boot order expects.
  case "$1" in
    cd)   echo "d" ;;
    disk) echo "c" ;;
    *)
      echo "error: invalid --from value '$1'. valid options are 'cd' or 'disk'." >&2
      exit 1
      ;;
  esac
}

validate_disk_size() {
  # Accepts formats like 40, 500M, 60G, 2T (case-insensitive for the unit)
  if [[ ! "$1" =~ ^[1-9][0-9]*[kKmMgGtT]?$ ]]; then
    echo "error: invalid disk size '$1'. format should be a number followed by an optional unit (e.g. 40G, 500M)." >&2
    exit 1
  fi
}

set_boot_mode() {
  if [[ "${BOOT_MODE_EXPLICIT}" -eq 1 && "${BOOT_MODE}" != "$1" ]]; then
    echo "error: --uefi and --bios are mutually exclusive." >&2
    exit 1
  fi
  BOOT_MODE="$1"
  BOOT_MODE_EXPLICIT=1
}

reset_vm() {
  if pid=$(pidof qemu-system-x86_64); then
    kill -TERM "${pid}" >/dev/null 2>&1
    sleep 1
  fi

  rm -f "${VDA}"
  rm -f "${UEFI_FIRMWARE_VARS}"
}

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --reset-disk)
        RESET_DISK=1
        shift
        ;;
      --from)
        [[ $# -ge 2 ]] || { echo "error: --from requires a value ('cd' or 'disk')." >&2; exit 1; }
        BOOT_TYPE="$(resolve_boot_type "$2")"
        shift 2
        ;;
      --disk-size)
        [[ $# -ge 2 ]] || { echo "error: --disk-size requires a value (e.g. 60G)." >&2; exit 1; }
        VDA_SIZE="$2"
        validate_disk_size "${VDA_SIZE}"
        shift 2
        ;;
      --uefi)
        set_boot_mode "uefi"
        shift
        ;;
      --bios)
        set_boot_mode "bios"
        shift
        ;;
      --help)
        usage
        ;;
      *)
        echo "error: unknown option '$1'" >&2
        usage
        ;;
    esac
  done
}

main() {
  parse_args "$@"

  [[ "${RESET_DISK}" -eq 1 ]] && reset_vm

  # Create disk if it doesn't exist
  if [[ ! -f "${VDA}" ]]; then
    qemu-img create -f qcow2 -o compat=1.1 "${VDA}" "${VDA_SIZE}" >/dev/null
  fi

  # Create persistent UEFI NVRAM if it doesn't exist
  if [[ "${BOOT_MODE}" == "uefi" && ! -f "${UEFI_FIRMWARE_VARS}" ]]; then
    cp "${UEFI_FIRMWARE_VARS_TEMPLATE}" "${UEFI_FIRMWARE_VARS}"
  fi

  # shellcheck disable=SC2054
  QEMU_ARGS=(
    -m "${MEM}"
    -smp "${CORES}"
    -enable-kvm
    -cpu host
    -boot order="${BOOT_TYPE}"
    -cdrom "${ISO}"
    -drive file="${VDA}",if=virtio,format=qcow2
    -virtfs local,path="${PWD}",mount_tag=keystone,security_model=none,readonly=on
    -netdev user,id=net1,hostfwd=tcp::2222-:22
    -device virtio-net-pci,netdev=net1
    -netdev bridge,br=virbr0,id=net0
    -device virtio-net-pci,netdev=net0
    -spice port=5900,addr=127.0.0.1,disable-ticketing=on
    -device virtio-tablet-pci
    -vga qxl
  )

  # shellcheck disable=SC2054
  if [[ "${BOOT_MODE}" == "uefi" ]]; then
    QEMU_ARGS+=(
      -drive if=pflash,format=raw,readonly=on,file="${UEFI_FIRMWARE_CODE}"
      -drive if=pflash,format=raw,file="${UEFI_FIRMWARE_VARS}"
    )
  else
    QEMU_ARGS+=(
      -bios "${BIOS_FIRMWARE_FILE}"
    )
  fi

  qemu-system-x86_64 "${QEMU_ARGS[@]}" & disown
  QEMU_PID=$!
  echo "info: virtual machine is running with process id: '${QEMU_PID}'"
}

main "$@"
