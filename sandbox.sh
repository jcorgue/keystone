#!/usr/bin/env bash
# Throwaway VM for manual and integration tests, booted from the official Arch Linux ISO.
#
# The ISO is downloaded and verified on first use. A cloud-init seed (a second CD labelled CIDATA) gives root an
# SSH key, mounts this checkout read-only on /media/keystone over 9p, and points bootstrap.sh at it. The installed
# system has no cloud-init: log in to it with the SSH access its config sets up.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Everything one VM uses lives in SANDBOX_DIR: integration tests give each VM its own, with its own SSH port.
# The ISO is shared, so it's only downloaded once.
SANDBOX_DIR="${SANDBOX_DIR:-${REPO_DIR}/.test_environment}"
ISO_DIR="${SANDBOX_ISO_DIR:-${REPO_DIR}/.test_environment}"
SSH_PORT="${SANDBOX_SSH_PORT:-2222}"
SSH_USER="${SANDBOX_SSH_USER:-root}"
CORES="${SANDBOX_CORES:-4}"
MEM="${SANDBOX_MEM:-8G}"
WAIT_TIMEOUT="${SANDBOX_WAIT_TIMEOUT:-300}"  # Seconds `start --wait` waits for SSH

VDA="${SANDBOX_DIR}/arch.qcow2"
VDA_SERIAL="keystone-vda"  # virtio-blk keeps 20 characters at most; udev links it as /dev/disk/by-id/virtio-keystone-vda
EXTRA_DISK_PREFIX="${SANDBOX_DIR}/extra"  # extra1.qcow2, extra2.qcow2… attached as vdb, vdc…
PID_FILE="${SANDBOX_DIR}/qemu.pid"
SERIAL_LOG="${SANDBOX_DIR}/serial.log"
# QEMU's human monitor: integration tests take screenshots and type the LUKS passphrase through it
MONITOR_SOCKET="${SANDBOX_DIR}/monitor.sock"
SSH_KEY="${SANDBOX_DIR}/id_ed25519"
SEED_DIR="${SANDBOX_DIR}/seed"
SEED_ISO="${SANDBOX_DIR}/cidata.iso"
UEFI_FIRMWARE_VARS="${SANDBOX_DIR}/OVMF_VARS.fd"

ISO_MIRROR="https://geo.mirror.pkgbuild.com/iso/latest"
ISO_PATTERN="archlinux-[0-9][0-9][0-9][0-9].[0-9][0-9].[0-9][0-9]-x86_64.iso"

# Where the checkout is mounted in the live system, and the 9p tag that QEMU shares it under and cloud-init mounts
GUEST_SOURCE="/media/keystone"
SOURCE_MOUNT_TAG="keystone"

# UEFI firmware: Arch paths first, then Debian/Ubuntu (CI runners)
UEFI_FIRMWARE_CODE_CANDIDATES=(/usr/share/ovmf/x64/OVMF_CODE.4m.fd /usr/share/OVMF/OVMF_CODE_4M.fd)
UEFI_FIRMWARE_VARS_CANDIDATES=(/usr/share/ovmf/x64/OVMF_VARS.4m.fd /usr/share/OVMF/OVMF_VARS_4M.fd)

# SPICE display, only with --display
SPICE_PORT=5900

# Options of `start`
BOOT_TYPE="c"  # qemu -boot order value: 'c' = disk, 'd' = first CD (the ISO)
DEFAULT_VDA_SIZE="64G"
VDA_SIZE="${DEFAULT_VDA_SIZE}"
EXTRA_DISKS=0
EXTRA_DISKS_SIZE=4G
BOOT_MODE="bios"
BOOT_MODE_EXPLICIT=0  # whether --uefi/--bios was passed, to catch conflicts
RESET_DISK=0
REFRESH_ISO=0
DISPLAY_ENABLED=0
WAIT=0

usage() {
  cat <<EOF
usage: $0 [start] [--from cd|disk] [--uefi|--bios] [--reset-disk] [--extra-disks N] [--disk-size SIZE]
                  [--display] [--wait] [--refresh-iso]
       $0 ssh [COMMAND...]
       $0 stop
       $0 fetch-iso
       $0 --help

Commands:
  start                  Boot the VM in the background (the default command).
  ssh [COMMAND...]       Log in to the VM, or run COMMAND in it, as \$SANDBOX_SSH_USER (default root).
  stop                   Power the VM off at once. For a clean shutdown: $0 ssh poweroff
  fetch-iso              Download the latest ISO to \$SANDBOX_ISO_DIR unless it's already there, and print its path.

Options of start:
  --from cd|disk         Boot from 'cd' (the ISO) or 'disk' (the qcow2 image). Default is disk.
  --uefi                 Set the boot mode to UEFI.
  --bios                 Set the boot mode to BIOS (the default).
  --reset-disk           Stop the VM, then delete the virtual disks and the UEFI variables.
  --extra-disks N        Make sure N extra disks of ${EXTRA_DISKS_SIZE} exist (vdb, vdc…), from 0 to 9. Every existing
                         one is attached on each start, with or without this option, until --reset-disk.
  --disk-size SIZE       Size of a new main disk, vda (e.g. 60G). Default is ${DEFAULT_VDA_SIZE}.
  --display              Add a SPICE display on 127.0.0.1:${SPICE_PORT}
                         (e.g. remote-viewer spice://127.0.0.1:${SPICE_PORT}).
  --wait                 Return once SSH answers (at most ${WAIT_TIMEOUT}s), and cloud-init is done on the ISO.
  --refresh-iso          Download the latest ISO, even if one is already cached.

Environment: SANDBOX_DIR, SANDBOX_ISO_DIR, SANDBOX_SSH_PORT, SANDBOX_SSH_USER, SANDBOX_CORES, SANDBOX_MEM,
SANDBOX_WAIT_TIMEOUT. Defaults keep everything in .test_environment/ with SSH on 127.0.0.1:2222.
EOF
  exit 0
}

die() {
  echo "error: $*" >&2
  exit 1
}

require_commands() {
  local cmd
  for cmd in "$@"; do
    command -v "${cmd}" >/dev/null || die "'${cmd}' is required but not installed"
  done
}

first_existing() {
  # Prints the first argument that is an existing file
  local path
  for path in "$@"; do
    [[ -f "${path}" ]] && { echo "${path}"; return 0; }
  done
  return 1
}

resolve_boot_type() {
  # Translates the user-facing --from value into the letter qemu's -boot order expects
  case "$1" in
    cd)   echo "d" ;;
    disk) echo "c" ;;
    *)    die "invalid --from value '$1': expected 'cd' or 'disk'" ;;
  esac
}

validate_disk_size() {
  # Accepts formats like 40, 500M, 60G, 2T (case-insensitive for the unit)
  [[ "$1" =~ ^[1-9][0-9]*[kKmMgGtT]?$ ]] \
    || die "invalid disk size '$1': expected a number followed by an optional unit (e.g. 40G, 500M)"
}

set_boot_mode() {
  if [[ "${BOOT_MODE_EXPLICIT}" -eq 1 && "${BOOT_MODE}" != "$1" ]]; then
    die "--uefi and --bios are mutually exclusive"
  fi
  BOOT_MODE="$1"
  BOOT_MODE_EXPLICIT=1
}

parse_start_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --from)
        [[ $# -ge 2 ]] || die "--from requires a value ('cd' or 'disk')"
        BOOT_TYPE="$(resolve_boot_type "$2")"
        shift 2
        ;;
      --uefi)        set_boot_mode "uefi"; shift ;;
      --bios)        set_boot_mode "bios"; shift ;;
      --reset-disk)  RESET_DISK=1; shift ;;
      --extra-disks)
        [[ $# -ge 2 ]] && [[ $2 =~ ^[0-9]$ ]] || die "--extra-disks requires a number from 0 to 9 (e.g. 2)"
        EXTRA_DISKS="$2"
        shift 2
        ;;
      --disk-size)
        [[ $# -ge 2 ]] || die "--disk-size requires a value (e.g. 60G)"
        validate_disk_size "$2"
        VDA_SIZE="$2"
        shift 2
        ;;
      --display)     DISPLAY_ENABLED=1; shift ;;
      --wait)        WAIT=1; shift ;;
      --refresh-iso) REFRESH_ISO=1; shift ;;
      --help)        usage ;;
      *)             die "unknown option '$1': see '$0 --help'" ;;
    esac
  done
}

# ----------------------
# VM process
# ----------------------

is_running() {
  # QEMU removes its pid file when it exits; a stale one (e.g. after kill -9) points to no process
  [[ -f "${PID_FILE}" ]] && kill -0 "$(<"${PID_FILE}")" 2>/dev/null
}

stop_vm() {
  if ! is_running; then
    echo "info: the virtual machine is not running"
    return 0
  fi

  local pid
  pid="$(<"${PID_FILE}")"
  kill -TERM "${pid}"
  for _ in {1..20}; do
    kill -0 "${pid}" 2>/dev/null || { echo "info: virtual machine stopped"; return 0; }
    sleep 0.5
  done
  die "the virtual machine (pid ${pid}) didn't stop within 10s"
}

reset_vm() {
  stop_vm
  rm -f "${VDA}" "${EXTRA_DISK_PREFIX}"*.qcow2 "${UEFI_FIRMWARE_VARS}"
}

# ----------------------
# ISO and cloud-init seed
# ----------------------

cached_iso() {
  # Prints the newest cached ISO, or nothing (compgen fails when nothing matches)
  { compgen -G "${ISO_DIR}/${ISO_PATTERN}" || true; } | sort | tail -n 1
}

fetch_iso() {
  local sums line name
  sums="$(curl -fsSL "${ISO_MIRROR}/sha256sums.txt")" || die "can't download the ISO checksums from ${ISO_MIRROR}"
  line="$(grep -E "  ${ISO_PATTERN}\$" <<<"${sums}")" || die "no dated ISO in ${ISO_MIRROR}/sha256sums.txt"
  name="${line##* }"

  if [[ -f "${ISO_DIR}/${name}" ]]; then
    echo "info: ${name} is the latest ISO"
    return 0
  fi

  echo "info: downloading ${name}..."
  mkdir -p "${ISO_DIR}"
  curl -fL --progress-bar -o "${ISO_DIR}/${name}.part" "${ISO_MIRROR}/${name}" || die "can't download ${name}"
  (cd "${ISO_DIR}" && sha256sum --quiet -c <<<"${line/%${name}/${name}.part}") \
    || { rm -f "${ISO_DIR}/${name}.part"; die "${name} doesn't match its checksum"; }
  mv "${ISO_DIR}/${name}.part" "${ISO_DIR}/${name}"

  # Older ISOs are only taking up space now
  local old
  for old in "${ISO_DIR}"/${ISO_PATTERN}; do
    [[ "${old}" == "${ISO_DIR}/${name}" ]] || rm -f "${old}"
  done
}

write_seed() {
  # The key only lets this VM in; it never leaves SANDBOX_DIR
  [[ -f "${SSH_KEY}" ]] || ssh-keygen -q -t ed25519 -N "" -C keystone-sandbox -f "${SSH_KEY}"

  mkdir -p "${SEED_DIR}"
  printf 'instance-id: keystone-sandbox\n' >"${SEED_DIR}/meta-data"
  # /etc/environment is read by PAM for every SSH session, interactive or not, so bootstrap.sh finds the checkout
  cat >"${SEED_DIR}/user-data" <<EOF
#cloud-config
users:
  - name: root
    ssh_authorized_keys:
      - $(<"${SSH_KEY}.pub")
mounts:
  - [${SOURCE_MOUNT_TAG}, ${GUEST_SOURCE}, 9p, "trans=virtio,version=9p2000.L,ro,nofail", "0", "0"]
write_files:
  - path: /etc/environment
    append: true
    content: |
      KEYSTONE_SOURCE=${GUEST_SOURCE}
EOF

  local out
  out="$(xorriso -as mkisofs -output "${SEED_ISO}" -volid CIDATA -joliet -rock \
    "${SEED_DIR}/user-data" "${SEED_DIR}/meta-data" 2>&1)" \
    || { echo "${out}" >&2; die "can't create the cloud-init seed"; }
}

# ----------------------
# SSH
# ----------------------

ssh_vm() {
  # The host key changes on every boot of the ISO: don't record or check it
  ssh -i "${SSH_KEY}" -p "${SSH_PORT}" \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    "${SSH_USER}@127.0.0.1" "$@"
}

wait_for_ssh() {
  echo "info: waiting for SSH on 127.0.0.1:${SSH_PORT}..."
  local deadline=$((SECONDS + WAIT_TIMEOUT))
  until ssh_vm -o BatchMode=yes -o ConnectTimeout=3 true 2>/dev/null; do
    is_running || die "the virtual machine stopped while waiting for SSH: see ${SERIAL_LOG}"
    ((SECONDS < deadline)) || die "SSH didn't answer within ${WAIT_TIMEOUT}s: see ${SERIAL_LOG}"
    sleep 3
  done

  # On the ISO, cloud-init mounts the checkout after sshd is up. Exit code 2 means done with recoverable errors
  # (the ISO's root can't be resized, which is expected).
  local cloud_init_done='command -v cloud-init >/dev/null || exit 0; cloud-init status --wait >/dev/null; [ $? -ne 1 ]'
  ssh_vm -o BatchMode=yes "${cloud_init_done}" \
    || die "cloud-init failed in the virtual machine: run '$0 ssh cloud-init status --long'"
  echo "info: the virtual machine is ready: $0 ssh"
}

# ----------------------
# Disks handling
# ----------------------

create_disk() {
  qemu-img create -q -f qcow2 -o compat=1.1 "$1" "$2"
}

create_extra_disks() {
  local disk i
  for ((i = 1; i <= $1; i++)); do
    disk="${EXTRA_DISK_PREFIX}${i}.qcow2"
    [[ -f ${disk} ]] || create_disk "${disk}" "${EXTRA_DISKS_SIZE}"
  done
}

# ----------------------
# Commands
# ----------------------

start() {
  parse_start_args "$@"
  require_commands qemu-system-x86_64 qemu-img xorriso ssh ssh-keygen curl sha256sum

  [[ "${RESET_DISK}" -eq 1 ]] && reset_vm
  is_running && die "the virtual machine is already running (pid $(<"${PID_FILE}")): stop it first with '$0 stop'"

  mkdir -p "${SANDBOX_DIR}"
  if [[ "${REFRESH_ISO}" -eq 1 || -z "$(cached_iso)" ]]; then
    fetch_iso
  fi
  local iso
  iso="$(cached_iso)"

  [[ -f "${VDA}" ]] || create_disk "${VDA}" "${VDA_SIZE}"
  create_extra_disks "${EXTRA_DISKS}"
  write_seed

  # The ISO is the first CD so firmware boots it (-boot order=d); the seed comes second
  # shellcheck disable=SC2054
  local qemu_args=(
    -name keystone-sandbox
    -m "${MEM}"
    -smp "${CORES}"
    -enable-kvm
    -cpu host
    -boot order="${BOOT_TYPE}"
    -drive file="${iso}",media=cdrom,readonly=on,index=0
    -drive file="${SEED_ISO}",media=cdrom,readonly=on,index=1
    # The main disk has a serial, so udev links it in /dev/disk/by-id as on real hardware; the extra disks have none,
    # so they only have a by-path link. QEMU only takes a serial on the device, so every disk is one, in order: vda
    # first, then vdb…
    -drive file="${VDA}",if=none,id=vda,format=qcow2
    -device virtio-blk-pci,drive=vda,serial="${VDA_SERIAL}"
    -virtfs local,path="${REPO_DIR}",mount_tag="${SOURCE_MOUNT_TAG}",security_model=none,readonly=on
    -netdev user,id=net0,hostfwd=tcp:127.0.0.1:"${SSH_PORT}"-:22
    -device virtio-net-pci,netdev=net0
    -serial file:"${SERIAL_LOG}"
    -monitor unix:"${MONITOR_SOCKET}",server=on,wait=off
    -daemonize
    -pidfile "${PID_FILE}"
  )

  # Append the extra disks to the VM (if any)
  local f i=0
  for f in "${EXTRA_DISK_PREFIX}"*.qcow2; do
    [[ -f "${f}" ]] || continue
    i=$((i + 1))
    # shellcheck disable=SC2054
    qemu_args+=(-drive "file=${f},if=none,id=extra${i},format=qcow2" -device "virtio-blk-pci,drive=extra${i}")
  done

  if [[ "${BOOT_MODE}" == "uefi" ]]; then
    local code vars missing="UEFI firmware not found: install ovmf/edk2-ovmf"
    code="$(first_existing "${UEFI_FIRMWARE_CODE_CANDIDATES[@]}")" || die "${missing}"
    vars="$(first_existing "${UEFI_FIRMWARE_VARS_CANDIDATES[@]}")" || die "${missing}"
    # The variables persist next to the disk: the installed system's boot entry lives there
    [[ -f "${UEFI_FIRMWARE_VARS}" ]] || cp "${vars}" "${UEFI_FIRMWARE_VARS}"
    # shellcheck disable=SC2054
    qemu_args+=(
      -drive if=pflash,format=raw,readonly=on,file="${code}"
      -drive if=pflash,format=raw,file="${UEFI_FIRMWARE_VARS}"
    )
  fi

  if [[ "${DISPLAY_ENABLED}" -eq 1 ]]; then
    # shellcheck disable=SC2054
    qemu_args+=(-spice port="${SPICE_PORT}",addr=127.0.0.1,disable-ticketing=on -device virtio-tablet-pci -vga qxl)
  else
    qemu_args+=(-display none)
  fi

  # -daemonize returns once the VM has started, so a bad option or a busy port fails here
  qemu-system-x86_64 "${qemu_args[@]}"
  echo "info: virtual machine running (${BOOT_MODE}, pid $(<"${PID_FILE}"), SSH on 127.0.0.1:${SSH_PORT})"

  [[ "${WAIT}" -eq 1 ]] && wait_for_ssh
  return 0
}

main() {
  case "${1:-}" in
    ssh)
      shift
      [[ -f "${SSH_KEY}" ]] || die "no SSH key in ${SANDBOX_DIR}: start the virtual machine first"
      ssh_vm "$@"
      ;;
    stop)
      [[ $# -eq 1 ]] || die "stop takes no options"
      stop_vm
      ;;
    fetch-iso)
      [[ $# -eq 1 ]] || die "fetch-iso takes no options"
      require_commands curl sha256sum
      fetch_iso >&2
      cached_iso
      ;;
    start)
      shift
      start "$@"
      ;;
    --help)
      usage
      ;;
    *)
      start "$@"
      ;;
  esac
}

main "$@"
