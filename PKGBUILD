# Maintainer: Javi Correa <jcorgue@pm.me>

pkgname="keystone"
pkgver=0.1.0
_python=3.12.16
pkgrel=1
pkgdesc="Declarative Arch Linux configuration, using Ansible as the execution engine."
url="https://github.com/jcorgue/keystone"
license=("MIT")
arch=("x86_64")
depends=(git python)
makedepends=(uv python-poetry python-poetry-plugin-export)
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

  uv python install --no-bin "$_python"
  poetry --directory "${startdir}" export --output "${srcdir}/requirements.txt"
  uv venv --relocatable --python "$_python" --python-preference only-managed "${dest}/venv"
  uv pip install --python "${dest}/venv/bin/python" --require-hashes -r "${srcdir}/requirements.txt"
  uv pip install --python "${dest}/venv/bin/python" --no-deps "${startdir}"
  uv pip check --python "${dest}/venv/bin/python"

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
