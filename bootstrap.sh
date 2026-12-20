#!/usr/bin/env bash
# Prepare the Arch live ISO to run keystone: fetch the keystone source (remote tarball or local checkout), build the
# Arch package from its PKGBUILD (ADR-0010) and extract it into /tmp, leaving no build tools or files behind but the
# package, which `keystone install` installs on the target.

set -uo pipefail

# Paths. Everything goes in /tmp, a tmpfs the ISO sizes at half the RAM: its root is an overlay of only 256 MB, which
# holds the build dependencies but not the installed package.
NAME="keystone"
TMP_DIR="/tmp"
DOWNLOAD_DIR="${TMP_DIR}/${NAME}-source"
REPO_TARBALL="${TMP_DIR}/${NAME}.tar.gz"
BUILD_DIR="${TMP_DIR}/${NAME}-build"
INSTALL_DIR="${TMP_DIR}/${NAME}"
# Kept for `keystone install`, which installs it on the target: the target gets the keystone that installed it
PACKAGE_FILE="${TMP_DIR}/${NAME}.pkg.tar.zst"
# A build goes into these first, and replaces the working install only once complete: a failed build keeps it
INSTALL_DIR_NEW="${INSTALL_DIR}.new"
PACKAGE_FILE_NEW="${PACKAGE_FILE}.new"
KEYSTONE_LINK="/usr/local/bin/${NAME}"
PACMAN_CACHE_DIR="/var/cache/pacman/pkg"
ISSUES_URL="https://github.com/jcorgue/keystone/issues"

# makepkg refuses to run as root, so it builds as this temporary user, whose home is BUILD_DIR
BUILD_USER="${NAME}-build"

# Free space /tmp needs: the build and the extracted package peak at ~550 MB. A previous install stays until the new
# one replaces it, and counts as used space
MIN_TMP_FREE_MB=1024

# Directory makepkg builds from, set by `fetch_source`. NEVER delete it: when
# KEYSTONE_SOURCE is a local checkout, SOURCE_DIR is the user's own repo.
SOURCE_DIR=""

# Build dependencies this script installed, set by `install_makedepends`: the
# PKGBUILD's makedepends, plus fakeroot, which makepkg itself needs. Only these
# are removed: a package that was already there stays.
INSTALLED_MAKEDEPENDS=()

# Package source: a tarball URL (default: main on GitHub) or a local directory.
# For local development, point it at the checkout shared by sandbox.sh over 9p
# to install the working tree instead of downloading:
# `KEYSTONE_SOURCE=/media/keystone /media/keystone/bootstrap.sh`
# Where `sandbox.sh` mounts the checkout (its GUEST_SOURCE), named in the errors about `KEYSTONE_SOURCE`
SANDBOX_SOURCE="/media/keystone"
KEYSTONE_SOURCE="${KEYSTONE_SOURCE:-https://github.com/jcorgue/keystone/archive/refs/heads/main.tar.gz}"

# URL used to ensure Internet connection
TEST_URL="https://github.com"

# Error codes
ERR_USER_INTERRUPT=1
ERR_NO_NETWORK=2
ERR_LOW_TMP_SPACE=3
ERR_ALREADY_INSTALLED=4
ERR_NOT_ROOT=5
ERR_COMMAND_FAILED=6
ERR_INVALID_SOURCE=7

# shellcheck disable=SC2329
ctrl_c() {
    echo "warning: The execution was interrupted. Cleaning up..." >&2
    rollback "${ERR_USER_INTERRUPT}"
}

clean_build() {
    # Remove everything the build needed. No `ex`: it runs from `rollback` too,
    # and a failure here must not start another rollback.
    if [[ ${#INSTALLED_MAKEDEPENDS[@]} -gt 0 ]]; then
        echo "info: Removing ${NAME} build dependencies..."
        # Only those actually installed: an interrupted `pacman -S` installs none
        local installed=()
        mapfile -t installed < <(pacman -Qq "${INSTALLED_MAKEDEPENDS[@]}" 2>/dev/null)
        [[ ${#installed[@]} -gt 0 ]] && pacman -Rns --noconfirm "${installed[@]}" >/dev/null
        # Their downloads too, since the cache is on the ISO's small root overlay. An interrupted download leaves a
        # temporary directory behind, which `pacman -Sc` fails to read.
        rm -rf "${PACMAN_CACHE_DIR}"/download-*
        pacman -Sc --noconfirm >/dev/null
        INSTALLED_MAKEDEPENDS=()
    fi

    # `pkill` first: after a Ctrl+C, userdel refuses while the build's processes are still running
    if id -u "${BUILD_USER}" &>/dev/null; then
        pkill -KILL -u "${BUILD_USER}"
        userdel "${BUILD_USER}"
    fi

    rm -rf "${BUILD_DIR}" "${DOWNLOAD_DIR}" "${REPO_TARBALL}" "${INSTALL_DIR_NEW}" "${PACKAGE_FILE_NEW}"
}

rollback() {
    # Roll back the build. A previous install, if any, is left as it was: the new one only replaces it once
    # complete. A second Ctrl+C must not interrupt it.
    trap '' SIGINT SIGTERM
    clean_build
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
    # Installing packages with pacman, linking into /usr/local/bin and partitioning (keystone install) all need root.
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

check_tmp_space() {
    local used_mb free_mb
    read -r used_mb free_mb < <(df -m --output=used,avail "${TMP_DIR}" | tail -n 1)

    if [ "${free_mb}" -lt "${MIN_TMP_FREE_MB}" ]; then
        echo "fatal: ${TMP_DIR} needs at least ${MIN_TMP_FREE_MB} MB free to build ${NAME}; it has ${free_mb} MB." >&2
        echo "    Enlarge it (it lives in RAM) and run this script again:" >&2
        echo "        mount -o remount,size=$((used_mb + MIN_TMP_FREE_MB))M ${TMP_DIR}" >&2
        exit "${ERR_LOW_TMP_SPACE}"
    fi
}

check_source() {
    # KEYSTONE_SOURCE is a keystone checkout, by absolute path, or the URL of a source tarball: anything else fails
    # here, before anything changes, rather than being taken for one of them
    case "${KEYSTONE_SOURCE}" in
        /*)
            if [[ ! -f "${KEYSTONE_SOURCE}/PKGBUILD" ]]; then
                echo "fatal: KEYSTONE_SOURCE is '${KEYSTONE_SOURCE}', which is not a keystone checkout:" >&2
                echo "    it has no PKGBUILD." >&2
                if [[ "${KEYSTONE_SOURCE}" == "${SANDBOX_SOURCE}" ]]; then
                    echo "    sandbox.sh mounts the checkout there: check that the mount worked:" >&2
                    echo "        findmnt ${SANDBOX_SOURCE}" >&2
                else
                    echo "    In the sandbox VM, sandbox.sh mounts the checkout on ${SANDBOX_SOURCE}." >&2
                fi
                exit "${ERR_INVALID_SOURCE}"
            fi
            ;;
        https://* | http://*) ;;
        *)
            echo "fatal: KEYSTONE_SOURCE must be the absolute path of a keystone checkout or the http(s):// URL" >&2
            echo "    of a source tarball, not '${KEYSTONE_SOURCE}'. In the sandbox VM, sandbox.sh mounts the" >&2
            echo "    checkout on ${SANDBOX_SOURCE}; for the current directory:" >&2
            echo "        KEYSTONE_SOURCE=\"\$PWD\" $0" >&2
            exit "${ERR_INVALID_SOURCE}"
            ;;
    esac
}

check_if_installed() {
    if [[ -d "${INSTALL_DIR}" ]] || [[ -L "${KEYSTONE_LINK}" ]]; then
        while true; do
            read -r -p "warning: The script was already executed. Do you want to reinstall? [y/N]: " choice
            choice=${choice:-N}
            case "${choice}" in
                [yY])
                    # Nothing is removed yet: `install_keystone` replaces the current install once the new one is
                    # complete, so a failed reinstall keeps it
                    echo "info: Reinstalling..."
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

    echo "info: Downloading ${NAME} from '${KEYSTONE_SOURCE}'..."
    mkdir -p "${DOWNLOAD_DIR}"
    ex curl -fsSL -o "${REPO_TARBALL}" "${KEYSTONE_SOURCE}"
    ex tar -xf "${REPO_TARBALL}" -C "${DOWNLOAD_DIR}" --strip-components=1
    rm -f "${REPO_TARBALL}"

    SOURCE_DIR="${DOWNLOAD_DIR}"
}

create_build_user() {
    ex useradd --system --home-dir "${BUILD_DIR}" --shell /usr/bin/nologin "${BUILD_USER}"
    ex install -d -o "${BUILD_USER}" -g "${BUILD_USER}" "${BUILD_DIR}" "${BUILD_DIR}"/{build,pkg,src}
}

run_makepkg() {
    # makepkg on SOURCE_DIR's PKGBUILD, as the build user. SRCDEST too: makepkg downloads the sources next to the
    # PKGBUILD by default, and a local checkout may be read-only.
    runuser -u "${BUILD_USER}" -- env \
        BUILDDIR="${BUILD_DIR}/build" PKGDEST="${BUILD_DIR}/pkg" SRCDEST="${BUILD_DIR}/src" \
        makepkg --dir "${SOURCE_DIR}" "$@"
}

install_makedepends() {
    # The PKGBUILD's makedepends, as `makepkg --printsrcinfo` reads them
    local makedepends=()
    mapfile -t makedepends < <(run_makepkg --printsrcinfo | awk -F ' = ' '$1 == "\tmakedepends" { print $2 }')
    if [[ ${#makedepends[@]} -eq 0 ]]; then
        echo "fatal: Could not read the makedepends of '${SOURCE_DIR}/PKGBUILD'." >&2
        rollback "${ERR_COMMAND_FAILED}"
    fi

    # `pacman -T` prints the ones that aren't installed yet
    mapfile -t INSTALLED_MAKEDEPENDS < <(pacman -T fakeroot "${makedepends[@]}")
    [[ ${#INSTALLED_MAKEDEPENDS[@]} -eq 0 ]] && return

    echo "info: Installing ${NAME} build dependencies..."
    ex pacman -S --asdeps --noconfirm "${INSTALLED_MAKEDEPENDS[@]}" >/dev/null
}

install_keystone() {
    create_build_user
    # makepkg runs as the build user, which must be able to read the source: not so for a checkout under /root
    if ! runuser -u "${BUILD_USER}" -- test -r "${SOURCE_DIR}/PKGBUILD"; then
        echo "fatal: The build user can't read '${SOURCE_DIR}'." >&2
        echo "    Move the checkout somewhere every user can read, e.g. under ${TMP_DIR}, or use ${SANDBOX_SOURCE}." >&2
        rollback "${ERR_INVALID_SOURCE}"
    fi
    install_makedepends

    echo "info: Building the ${NAME} package..."
    ex run_makepkg --noconfirm

    # The path makepkg wrote the package to. The PKGBUILD builds one (no split packages, no debug package): anything
    # else is a change to it this script doesn't handle
    local packages=()
    mapfile -t packages < <(run_makepkg --packagelist)
    if [[ ${#packages[@]} -ne 1 ]]; then
        echo "fatal: makepkg lists ${#packages[@]} packages instead of one: ${packages[*]}" >&2
        echo "    This is probably a keystone bug: please report it at ${ISSUES_URL}" >&2
        rollback "${ERR_COMMAND_FAILED}"
    fi

    # Owned by root: the build user that made it is deleted afterwards
    ex install -m 644 -o root -g root "${packages[0]}" "${PACKAGE_FILE_NEW}"
    echo "info: Installing ${NAME} in '${INSTALL_DIR}'..."
    ex mkdir -p "${INSTALL_DIR_NEW}"
    ex tar -xf "${PACKAGE_FILE_NEW}" -C "${INSTALL_DIR_NEW}" \
        --exclude='.BUILDINFO' --exclude='.MTREE' --exclude='.PKGINFO'

    # Replace a previous install only now that the new one is complete. Not interruptible: a Ctrl+C between removing
    # the old one and moving the new one into place would leave neither
    trap '' SIGINT SIGTERM
    ex rm -rf "${INSTALL_DIR}"
    ex mv -T "${INSTALL_DIR_NEW}" "${INSTALL_DIR}"
    ex mv -f "${PACKAGE_FILE_NEW}" "${PACKAGE_FILE}"
    ex ln -sfn "${INSTALL_DIR}/usr/bin/${NAME}" "${KEYSTONE_LINK}"
    trap ctrl_c SIGINT SIGTERM

    clean_build
}

main() {
    echo "info: Installation initialized. Loading prechecks..."

    # Run pre-checks
    check_source
    check_root
    check_network
    check_tmp_space
    check_if_installed

    # Trap `ctrl_c` only after checks are passed
    trap ctrl_c SIGINT SIGTERM

    echo "info: Prechecks successfully passed. Proceeding with the installation..."

    # Fetch the project and install it
    sync_pacman_dbs
    install_git
    # runuser keeps the working directory, and the build user must be able to read it: not so if bootstrap.sh runs
    # from /root
    ex cd "${TMP_DIR}"
    clean_build # Leftovers of a run killed before it could roll back
    fetch_source
    install_keystone

    cat <<EOF

success: keystone is installed. Available commands:

    keystone init [--host <host>] [<path>]                  Generate a config repo for this machine
    keystone validate --host <host> [--ref <ref>] <repo>    Check a host's config without installing
    keystone install --host <host> [--ref <ref>] <repo>     Install a host from its committed config

You can run any command with the --help flag for more information.

EOF
}

main "$@"
