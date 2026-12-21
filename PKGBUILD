# Maintainer: Javi Correa <jcorgue@pm.me>
# makepkg reads the package variables and sets srcdir, pkgdir and startdir
# shellcheck shell=bash disable=SC2034,SC2154

pkgname="keystone"
pkgver=0.1.0
_python=3.12.16
# Poetry exports poetry.lock for the venv, run by uv on the bundled Python rather than from the system one
_poetry=2.4.1
_poetry_export=1.10.2
pkgrel=1
pkgdesc="Declarative Arch Linux configuration, using Ansible as the execution engine."
url="https://github.com/jcorgue/keystone"
license=("MIT")
arch=("x86_64")
depends=(git python)
makedepends=(uv)
_galaxy=https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/artifacts
_community_general=10.7.6
_community_crypto=2.26.6
_ansible_posix=1.6.2
source=("${_galaxy}/community-general-${_community_general}.tar.gz"
        "${_galaxy}/community-crypto-${_community_crypto}.tar.gz"
        "${_galaxy}/ansible-posix-${_ansible_posix}.tar.gz")
noextract=("${source[@]##*/}")   # makepkg extracts tarballs by default: keep them as they are
b2sums=('fe8ace37bfce898aaf02ee979ccf8f177449e107dc6782841a4f79327621a8f89df3734a84575a2617574e641f102e804f238d72aaf9e2449cb5f7fdbbb3783d'
        '788598eeb99773766d0577a7221ec9231e9ca89a0b6669672cba23b8d8035e985eae7576fdd9f8b7dd7f32c5129d492580e51225d8fca8d64226c63f16aba83b'
        'b49fe92e4631031bfa91c0f400eba2b008da3f094ce476f54e07bb5147d53d3ee50690ef55367ee75b49d435824ec4222462632d4c9de8ffb3b9c989b097330f')
options=(!strip !debug)

_strip_pkgdir() {
  # remove mentions of $pkgdir in files and symlinks
  grep -rIlZ "${pkgdir}" "${pkgdir}" | xargs -0 -r sed -i "s|$pkgdir||g"
  find "${pkgdir}" -type l -print0 |
    while IFS= read -r -d '' _link; do
      _target=$(readlink -- "$_link")
      if [[ ${_target} == "${pkgdir}"/* ]]; then
        # use relative symlinks to avoid broken links pointing to $pkgdir
        ln -sfnr "${_target}" "${_link}"
      fi
    done

  # fail if there are still references to $pkgdir
  if grep -RIq -- "${pkgdir}" "${pkgdir}" || find "${pkgdir}" -type l -lname "${pkgdir}/*" | grep -q .; then
    echo "==> ERROR: references to \$pkgdir left in the package" >&2
    return 1
  fi
}

package(){
  install -d "${pkgdir}/usr/bin"
  install -Dm644 "${startdir}/LICENSE" "${pkgdir}/usr/share/licenses/${pkgname}/LICENSE"
  ln -s ../lib/keystone/venv/bin/keystone "${pkgdir}/usr/bin/keystone"

  # standalone Python and virtual environment, both inside the package
  local dest="${pkgdir}/usr/lib/${pkgname}"
  export UV_CACHE_DIR="${srcdir}/uv-cache"
  export UV_LINK_MODE=copy
  export UV_NO_INSTALLER_METADATA=1
  export UV_PYTHON_INSTALL_DIR="${dest}/python"
  export PYTHONDONTWRITEBYTECODE=1
  export ANSIBLE_HOME="${srcdir}/ansible-home"

  uv python install --no-bin "$_python"
  uv tool run --python "$_python" --python-preference only-managed \
    --from "poetry==${_poetry}" --with "poetry-plugin-export==${_poetry_export}" \
    poetry --directory "${startdir}" export --output "${srcdir}/requirements.txt"
  uv venv --relocatable --python "$_python" --python-preference only-managed "${dest}/venv"
  uv pip install --python "${dest}/venv/bin/python" --require-hashes -r "${srcdir}/requirements.txt"
  uv pip install --python "${dest}/venv/bin/python" --no-deps "${startdir}"
  uv pip check --python "${dest}/venv/bin/python"

  # install ansible collections
  "${dest}/venv/bin/ansible-galaxy" collection install --offline \
    -p "${dest}/venv/ansible-collections" "${srcdir}"/*.tar.gz

  # Tcl/Tk only serves tkinter (GUI), which keystone doesn't use; its libraries carry the
  # build machine's RUNPATH (/tools/deps/lib)
  local _py="${dest}/python/cpython-${_python}-linux-${CARCH}-gnu"
  rm -rf "${_py}"/lib/{libtcl9.0.so,libtcl9tk9.0.so,itcl4.3.9,tcl9,tcl9.0,thread3.0.7,tk9.0} \
    "${_py}/lib/python${_python%.*}"/{tkinter,idlelib,turtledemo} \
    "${_py}/lib/python${_python%.*}"/lib-dynload/_tkinter.*.so

  _strip_pkgdir

  "${dest}/venv/bin/python" -m compileall -q -s "$pkgdir" -p / "$dest"
  # clean up `uv` files after installation
  rm -rf "${dest}"/python/{.lock,.temp,.gitignore} "${dest}"/venv/{.lock,.gitignore,CACHEDIR.TAG}
}
