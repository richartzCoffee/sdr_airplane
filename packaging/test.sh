#!/usr/bin/env bash
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
build=$root/packaging/build.sh

package_path() {
  "$build"
}

check_contents() {
  local deb=$1 path
  dpkg-deb --info "$deb" >/dev/null
  while IFS= read -r path; do
    case "$path" in
      ./|./DEBIAN/|./DEBIAN/control|./DEBIAN/conffiles|./DEBIAN/preinst|./DEBIAN/postinst|./DEBIAN/prerm|./DEBIAN/postrm|\
      ./etc/|./etc/sdr-airplane/|./etc/sdr-airplane/config.toml|\
      ./usr/lib/systemd/|./usr/lib/systemd/system/|./usr/lib/systemd/system/sdr-airplane.service|\
      ./usr/|./usr/bin/|./usr/bin/sdr-airplane|./usr/lib/|./usr/lib/sdr-airplane/|\
      ./usr/lib/sdr-airplane/src/|./usr/lib/sdr-airplane/src/*|\
      ./usr/lib/sdr-airplane/web/|./usr/lib/sdr-airplane/web/*)
        ;;
      *)
        echo "Arquivo inesperado no pacote: $path" >&2
        return 1
        ;;
    esac
    case "$path" in
      */data/*|*/tests/*|*/docs/*|*.sqlite|*.iq|*.cu8|*.cs8|*.cs16|*.cf32)
        echo "Dado local indevido no pacote: $path" >&2
        return 1
        ;;
    esac
  done < <(dpkg-deb --contents "$deb" | awk '{print $NF}')
}

write_fake_commands() {
  local bin=$1
  mkdir -p "$bin"
  cat > "$bin/systemctl" <<'EOF'
#!/bin/sh
echo "systemctl $*" >> "$SDR_TEST_LOG"
case "${1:-}" in
  is-active) [ "${SDR_TEST_READSB:-no}" = active ] ;;
  is-enabled)
    case "$*" in *sdr-airplane*) echo "${SDR_TEST_OWN:-enabled}"; [ "${SDR_TEST_OWN:-enabled}" = enabled ]; exit ;; esac
    [ "${SDR_TEST_READSB:-no}" = enabled ] ;;
  *) exit 0 ;;
esac
EOF
  cat > "$bin/getent" <<'EOF'
#!/bin/sh
[ "${SDR_TEST_ACCOUNT_EXISTS:-no}" = yes ] && exit 0
exit 2
EOF
  cat > "$bin/id" <<'EOF'
#!/bin/sh
exit 0
EOF
  cat > "$bin/addgroup" <<'EOF'
#!/bin/sh
echo "addgroup $*" >> "$SDR_TEST_LOG"
exit 0
EOF
  cat > "$bin/adduser" <<'EOF'
#!/bin/sh
echo "adduser $*" >> "$SDR_TEST_LOG"
[ "${SDR_TEST_FAIL_ADDUSER:-no}" = yes ] && exit 1
exit 0
EOF
  cat > "$bin/deluser" <<'EOF'
#!/bin/sh
echo "deluser $*" >> "$SDR_TEST_LOG"
exit 0
EOF
  cat > "$bin/delgroup" <<'EOF'
#!/bin/sh
echo "delgroup $*" >> "$SDR_TEST_LOG"
exit 0
EOF
  cat > "$bin/deb-systemd-helper" <<'EOF'
#!/bin/sh
echo "deb-systemd-helper $*" >> "$SDR_TEST_LOG"
exit 0
EOF
  cat > "$bin/runuser" <<'EOF'
#!/bin/sh
echo "runuser $*" >> "$SDR_TEST_LOG"
printf '%s\n' ABCD-EFGH
EOF
  cat > "$bin/hostname" <<'EOF'
#!/bin/sh
[ "${1:-}" = -I ] && printf '%s\n' '192.0.2.10' || printf '%s\n' radar
EOF
  cat > "$bin/chown" <<'EOF'
#!/bin/sh
echo "chown $*" >> "$SDR_TEST_LOG"
EOF
  chmod 755 "$bin"/*
}

copy_script() {
  local source=$1 target=$2 prefix=$3
  sed "s|/var/lib/sdr-airplane|$prefix/var/lib/sdr-airplane|g; s|/etc/sdr-airplane|$prefix/etc/sdr-airplane|g; s|/run/systemd/system|$prefix/run/systemd/system|g" \
    "$source" > "$target"
  chmod 755 "$target"
}

expect_log() {
  grep -Fqx "$1" "$SDR_TEST_LOG" || {
    echo "Chamada esperada ausente: $1" >&2
    return 1
  }
}

test_maintainers() {
  local deb=$1 tmp bin control rootfs
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/sdr-airplane-maintainers.XXXXXX")
  trap 'rm -rf "$tmp"' RETURN
  bin=$tmp/bin
  control=$tmp/control
  rootfs=$tmp/root
  mkdir -p "$control" "$rootfs/etc/sdr-airplane"
  dpkg-deb --control "$deb" "$control"
  for script in preinst postinst prerm postrm; do
    copy_script "$control/$script" "$tmp/$script" "$rootfs"
  done
  cp "$root/packaging/default-config.toml" "$rootfs/etc/sdr-airplane/config.toml"
  write_fake_commands "$bin"
  export SDR_TEST_LOG=$tmp/calls
  : > "$SDR_TEST_LOG"
  export PATH=$bin:$PATH

  # Instalação nova: readsb veio como dependência e o nosso serviço é iniciado.
  mkdir -p "$rootfs/run/systemd/system"
  export SDR_TEST_READSB=no SDR_TEST_FAIL_ADDUSER=no
  "$tmp/preinst" install
  "$tmp/postinst" configure
  expect_log 'systemctl disable --now readsb.service'
  expect_log 'deb-systemd-helper enable sdr-airplane.service'
  expect_log 'systemctl start sdr-airplane.service'

  # readsb já ocupava o receptor antes da instalação: não parar nem iniciar o radar.
  : > "$SDR_TEST_LOG"
  export SDR_TEST_READSB=active
  "$tmp/preinst" install
  "$tmp/postinst" configure > "$tmp/conflict-message"
  expect_log 'deb-systemd-helper disable sdr-airplane.service'
  if grep -Fq 'systemctl disable --now readsb.service' "$SDR_TEST_LOG" || \
    grep -Fq 'systemctl start sdr-airplane.service' "$SDR_TEST_LOG"; then
    echo 'O instalador interferiu com readsb já existente.' >&2
    return 1
  fi
  grep -Fq 'Para trocar:' "$tmp/conflict-message"

  # Atualização reinicia o serviço e nunca remove o estado existente.
  : > "$SDR_TEST_LOG"
  export SDR_TEST_READSB=no
  printf keep > "$rootfs/var/lib/sdr-airplane/marker"
  "$tmp/preinst" upgrade 0.0.0
  "$tmp/postinst" configure 0.0.0
  expect_log 'systemctl restart sdr-airplane.service'
  test -f "$rootfs/var/lib/sdr-airplane/marker"

  # Quem desligou o serviço não o encontra ligado depois de atualizar.
  : > "$SDR_TEST_LOG"
  SDR_TEST_OWN=disabled "$tmp/preinst" upgrade 0.0.0
  "$tmp/postinst" configure 0.0.0
  if grep -Eq 'systemctl (re)?start|deb-systemd-helper enable' "$SDR_TEST_LOG"; then
    echo 'A atualização religou um serviço desligado.' >&2
    return 1
  fi

  # Remover para o processo e mantém dados; reinstalar os preserva.
  : > "$SDR_TEST_LOG"
  "$tmp/prerm" remove
  "$tmp/postrm" remove
  expect_log 'systemctl stop sdr-airplane.service'
  test -f "$rootfs/var/lib/sdr-airplane/marker"
  "$tmp/preinst" install
  "$tmp/postinst" configure
  test -f "$rootfs/var/lib/sdr-airplane/marker"

  # Uma falha no meio (ao criar a conta de serviço) não apaga estado e a repetição funciona.
  : > "$SDR_TEST_LOG"
  export SDR_TEST_FAIL_ADDUSER=yes
  if "$tmp/postinst" configure; then
    echo 'A falha simulada de adduser deveria parar o postinst.' >&2
    return 1
  fi
  test -f "$rootfs/var/lib/sdr-airplane/marker"
  export SDR_TEST_FAIL_ADDUSER=no
  "$tmp/postinst" configure

  # Sem systemd, todos os scripts concluem sem tentar controlar serviços.
  : > "$SDR_TEST_LOG"
  rmdir "$rootfs/run/systemd/system"
  export SDR_TEST_READSB=no
  "$tmp/preinst" install
  "$tmp/postinst" configure > "$tmp/no-systemd-message"
  "$tmp/prerm" remove
  "$tmp/postrm" remove
  grep -Fq 'systemd não está ativo' "$tmp/no-systemd-message"
  if grep -Fq 'systemctl start sdr-airplane.service' "$SDR_TEST_LOG"; then
    echo 'Tentou iniciar serviço sem systemd.' >&2
    return 1
  fi

  # Purge é a única operação que apaga configuração, dados e usuário.
  mkdir -p "$rootfs/var/lib/sdr-airplane"
  printf keep > "$rootfs/var/lib/sdr-airplane/marker"
  export SDR_TEST_ACCOUNT_EXISTS=yes
  "$tmp/postrm" purge
  test ! -e "$rootfs/var/lib/sdr-airplane"
  test ! -e "$rootfs/etc/sdr-airplane"
  expect_log 'deluser --system sdr-airplane'
  expect_log 'delgroup --system sdr-airplane'
}

test_container() {
  local deb=$1 engine
  if [[ -n ${CONTAINER_ENGINE:-} ]]; then
    engine=$CONTAINER_ENGINE
  elif command -v docker >/dev/null 2>&1; then
    engine=docker
  elif command -v podman >/dev/null 2>&1; then
    engine=podman
  else
    echo 'É preciso docker ou podman para o teste Debian 13.' >&2
    return 1
  fi
  "$engine" run --rm -v "$deb:/work/package.deb:ro" debian:trixie sh -ec '
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y /work/package.deb
    test -x /usr/bin/sdr-airplane
    test -f /etc/sdr-airplane/config.toml
    test -d /var/lib/sdr-airplane
    runuser -u sdr-airplane -- env PYTHONPATH=/usr/lib/sdr-airplane/src \
      /usr/bin/python3 -m sdr_airplane --config /etc/sdr-airplane/config.toml \
      --simulate --no-browser --port 18080 >/tmp/sdr-airplane.log 2>&1 &
    pid=$!
    trap "kill $pid 2>/dev/null || true; wait $pid 2>/dev/null || true" EXIT
    python3 - <<"PY"
import time
from urllib.request import urlopen

for _ in range(40):
    try:
        with urlopen("http://127.0.0.1:18080/", timeout=1) as response:
            if response.status == 200:
                break
    except OSError:
        time.sleep(.25)
else:
    raise SystemExit("a página não abriu")
PY
    kill "$pid"
    wait "$pid" || true
    trap - EXIT
    printf keep > /var/lib/sdr-airplane/marker
    DEBIAN_FRONTEND=noninteractive apt-get install --reinstall -y /work/package.deb
    test -f /var/lib/sdr-airplane/marker
    DEBIAN_FRONTEND=noninteractive apt-get remove -y sdr-airplane
    test -f /var/lib/sdr-airplane/marker
    test -f /etc/sdr-airplane/config.toml
    DEBIAN_FRONTEND=noninteractive apt-get install -y /work/package.deb
    test -f /var/lib/sdr-airplane/marker
    DEBIAN_FRONTEND=noninteractive apt-get purge -y sdr-airplane
    test ! -e /var/lib/sdr-airplane
    test ! -e /etc/sdr-airplane
    ! id sdr-airplane >/dev/null 2>&1
  '
}

case "${1:-}" in
  --scripts)
    deb=$(package_path)
    check_contents "$deb"
    test_maintainers "$deb"
    ;;
  '')
    deb=$(package_path)
    check_contents "$deb"
    test_maintainers "$deb"
    test_container "$deb"
    ;;
  *)
    echo "Uso: $0 [--scripts]" >&2
    exit 2
    ;;
esac
