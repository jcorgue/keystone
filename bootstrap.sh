#!/usr/bin/env bash
# Prepare the Arch live ISO to run keystone: expand the tmpfs, fetch the
# keystone source (remote tarball or local checkout), create the virtual
# environment and install keystone with its dependencies.

set -uo pipefail

# Paths
TMP_DIR="/tmp"
INSTALL_DIR="${TMP_DIR}/keystone"
VENV_DIR="${TMP_DIR}/keystone-venv"
REPO_TARBALL="${TMP_DIR}/keystone.tar.gz"
KEYSTONE_LINK="/usr/local/bin/keystone"
ANSIBLE_PLAYBOOK_LINK="/usr/local/bin/ansible-playbook"

# Directory pip installs from, set by `fetch_source`. NEVER delete it: when
# KEYSTONE_SOURCE is a local checkout, SOURCE_DIR is the user's own repo.
SOURCE_DIR=""

# Package source: a tarball URL (default: main on GitHub) or a local directory.
# For local development, point it at the checkout shared by sandbox.sh over 9p
# to install the working tree instead of downloading:
#   KEYSTONE_SOURCE=/media/keystone /media/keystone/bootstrap.sh
KEYSTONE_SOURCE="${KEYSTONE_SOURCE:-https://github.com/jvicg/keystone/archive/refs/heads/main.tar.gz}"

# Collections dependencies
ANSIBLE_COLLECTIONS=(community.general community.crypto ansible.posix)

# URL used to ensure Internet connection
TEST_URL="https://github.com"

# Fraction of total RAM will be used to expand tmpfs, since there's no
# enough space in the ISO fs to store all the project
MIN_RAM_MB=3800
TMPFS_MIN_MB=1024
TMPFS_RAM_DIVISOR=8  # 1/8 parts of the total RAM to be used for the FS

# Error codes
ERR_USER_INTERRUPT=1
ERR_NO_NETWORK=2
ERR_LOW_RAM=3
ERR_ALREADY_INSTALLED=4
ERR_NOT_ROOT=5
ERR_COMMAND_FAILED=6

trap ctrl_c SIGINT SIGTERM

# shellcheck disable=SC2329
ctrl_c() {
    echo "warning: The execution was interrupted. Cleaning up..." >&2
    rollback "${ERR_USER_INTERRUPT}"
}

rollback() {
    # Rollback installation process
    [[ -d "${INSTALL_DIR}" ]] && rm -rf "${INSTALL_DIR}"
    [[ -d "${VENV_DIR}" ]] && rm -rf "${VENV_DIR}"
    [[ -f "${REPO_TARBALL}" ]] && rm -f "${REPO_TARBALL}"
    [[ -L "${KEYSTONE_LINK}" ]] && rm -f "${KEYSTONE_LINK}"
    [[ -L "${ANSIBLE_PLAYBOOK_LINK}" ]] && rm -f "${ANSIBLE_PLAYBOOK_LINK}"

    exit "$1"
}

ex() {
    # Run a command, rolling back if it fails.
    local rc=0

    "$@" || rc="$?"

    if [ "${rc}" -ne 0 ]; then
        echo "fatal: Errors occurred while running the command: '$*' (exit code: ${rc}) Terminating..." >&2
        rollback "${ERR_COMMAND_FAILED}"
    fi
}

check_root() {
    # Partitioning, mounting and remounting tmpfs all need root.
    if [ "$(id -u)" -ne 0 ]; then
        echo "fatal: This script must be run as root." >&2
        exit "${ERR_NOT_ROOT}"
    fi
}

check_network() {
    if ! curl -fsS --max-time 10 -o /dev/null "${TEST_URL}"; then
        echo "fatal: No network connection. Please check that you have access to the Internet." >&2
        exit "${ERR_NO_NETWORK}"
    fi
}

check_ram() {
    local ram_mb
    ram_mb="$(free -m | awk '/^Mem:/ {print $2}')"

    if [ "${ram_mb}" -lt "${MIN_RAM_MB}" ]; then
        echo "fatal: The system must have at least 4GB of RAM. The current system reports ${ram_mb}MB." >&2
        exit "${ERR_LOW_RAM}"
    fi
}

check_if_installed() {
    trap - SIGINT SIGTERM

    if [[ -d "${INSTALL_DIR}" ]] || [[ -L "${KEYSTONE_LINK}" ]]; then
        while true; do
            read -r -p "warning: The script was already executed. Do you want to reinstall? [y/N]: " choice
            choice=${choice:-N}
            case "${choice}" in
                [yY])
                    echo "info: Reinstalling..."
                    rm -rf "${INSTALL_DIR}" "${VENV_DIR}" "${KEYSTONE_LINK}" "${ANSIBLE_PLAYBOOK_LINK}"
                    break
                    ;;
                [nN])
                    echo "warning: Process aborted." >&2
                    exit "${ERR_ALREADY_INSTALLED}"
                    ;;
                *)
                    echo "warning: Invalid input. Please enter 'y' for Yes or 'n' for No." >&2
                    ;;
            esac
        done
    fi

    trap ctrl_c SIGINT SIGTERM
}

expand_tmpfs() {
    # Scale with available RAM to expand filesystem rather than a flat size
    local ram_mb tmpfs_mb
    ram_mb="$(free -m | awk '/^Mem:/ {print $2}')"
    tmpfs_mb=$(( ram_mb / TMPFS_RAM_DIVISOR ))

    if [ "${tmpfs_mb}" -lt "${TMPFS_MIN_MB}" ]; then
        tmpfs_mb="${TMPFS_MIN_MB}"
    fi

    echo "info: Expanding ${TMP_DIR} to ${tmpfs_mb}MB..."
    ex mount -o "remount,size=${tmpfs_mb}M" "${TMP_DIR}"
}

sync_pacman_dbs() {
    # The ISO ships without pacman sync databases. keystone needs them to check
    # that the packages in the config exist before touching any disk.
    echo "info: Syncing pacman databases..."
    ex pacman -Sy --noconfirm >/dev/null
}

install_git() {
    # The ISO doesn't ship git, and keystone needs it: `keystone init` commits
    # the repo it creates, and `keystone install` only installs committed
    # config, cloning a local repo as the user's working copy.
    echo "info: Installing git..."
    ex pacman -S --needed --noconfirm git >/dev/null
}

fetch_source() {
    # Check if `KEYSTONE_SOURCE` is passed to the script to skip downloading remote repo
    if [[ -d "${KEYSTONE_SOURCE}" ]]; then
        echo "info: Using local source at '${KEYSTONE_SOURCE}'."
        SOURCE_DIR="${KEYSTONE_SOURCE}"
        return
    fi

    echo "info: Downloading keystone from '${KEYSTONE_SOURCE}'..."
    mkdir -p "${INSTALL_DIR}"
    ex curl -fsSL -o "${REPO_TARBALL}" "${KEYSTONE_SOURCE}"
    ex tar -xf "${REPO_TARBALL}" -C "${INSTALL_DIR}" --strip-components=1
    rm -f "${REPO_TARBALL}"

    SOURCE_DIR="${INSTALL_DIR}"
}

install_keystone() {
    echo "info: Creating virtual environment..."
    ex python3 -m venv "${VENV_DIR}"

    # shellcheck disable=SC1091
    . "${VENV_DIR}/bin/activate"

    echo "info: Installing keystone and its dependencies..."
    ex pip install --quiet --upgrade pip
    ex pip install --quiet "${SOURCE_DIR}"

    # Link venv binaries to /usr/local/bin
    ex ln -sf "${VENV_DIR}/bin/keystone" "${KEYSTONE_LINK}"
    ex ln -sf "${VENV_DIR}/bin/ansible-playbook" "${ANSIBLE_PLAYBOOK_LINK}"

    echo "info: Installing Ansible collections..."
    ex ansible-galaxy collection install "${ANSIBLE_COLLECTIONS[@]}" >/dev/null
}

main() {
    echo "info: Installation initialized. Loading prechecks..."

    # Run pre-checks
    check_root
    check_network
    check_ram
    check_if_installed

    echo "info: Prechecks successfully passed. Proceeding with the installation..."

    # Expand tmpfs, fetch project and install it
    expand_tmpfs
    sync_pacman_dbs
    install_git
    cd "${TMP_DIR}" || exit "${ERR_COMMAND_FAILED}"
    fetch_source
    install_keystone

    cat <<EOF

success: keystone is installed. Available commands:

  keystone init [--host <host>] [<path>]                  Generate a config repo for this machine
  keystone validate --host <host> [--ref <ref>] <repo>    Check a host's config without installing
  keystone install --host <host> [--ref <ref>] <repo>     Install a host from its committed config

First install? Run 'keystone init': it asks a few questions and creates
./keystone-config, ready for 'keystone install --host <host> ./keystone-config'.

<repo> is a local path or an https:// URL of a git repo with a keystone.yml at its
root and one directory per host under hosts/. --ref picks a branch, tag or commit.

You can run any command with the --help flag for more information.

EOF
}

main "$@"
