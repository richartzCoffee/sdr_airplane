#!/usr/bin/env bash
# Gera o .deb sem usar arquivos locais que não estejam no Git.
set -euo pipefail
umask 022

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
package_dir=$root/packaging
version=$(sed -n 's/^version = "\([^"]*\)"$/\1/p' "$root/pyproject.toml" | head -n 1)

if [[ -z $version || ! $version =~ ^[0-9A-Za-z.+:~_-]+$ ]]; then
  echo "Versão inválida em pyproject.toml." >&2
  exit 1
fi

if [[ -n ${SOURCE_DATE_EPOCH:-} ]]; then
  epoch=$SOURCE_DATE_EPOCH
else
  epoch=$(git -C "$root" log -1 --format=%ct)
fi
if [[ ! $epoch =~ ^[0-9]+$ ]]; then
  echo "SOURCE_DATE_EPOCH precisa ser um instante Unix." >&2
  exit 1
fi
export SOURCE_DATE_EPOCH=$epoch

stage=$(mktemp -d "${TMPDIR:-/tmp}/sdr-airplane-deb.XXXXXX")
trap 'rm -rf "$stage"' EXIT
out_dir=$root/dist
out=$out_dir/sdr-airplane_"$version"_all.deb

chmod 755 "$stage"
install -d -m 0755 "$stage/DEBIAN" "$stage/etc" "$stage/etc/sdr-airplane" \
  "$stage/usr" "$stage/usr/bin" "$stage/usr/lib" "$stage/usr/lib/sdr-airplane" \
  "$stage/usr/lib/systemd" "$stage/usr/lib/systemd/system" "$out_dir"

sed "s/@VERSION@/$version/g" "$package_dir/debian/control.in" > "$stage/DEBIAN/control"
install -m 0644 "$package_dir/debian/conffiles" "$stage/DEBIAN/conffiles"
for script in preinst postinst prerm postrm; do
  install -m 0755 "$package_dir/debian/$script" "$stage/DEBIAN/$script"
done
install -m 0755 "$package_dir/sdr-airplane" "$stage/usr/bin/sdr-airplane"
install -m 0644 "$package_dir/default-config.toml" "$stage/etc/sdr-airplane/config.toml"
install -m 0644 "$package_dir/sdr-airplane.service" "$stage/usr/lib/systemd/system/sdr-airplane.service"

while IFS= read -r -d '' file; do
  source=$root/$file
  target=$stage/usr/lib/sdr-airplane/$file
  if [[ ! -f $source ]]; then
    echo "Arquivo versionado ausente: $file" >&2
    exit 1
  fi
  install -D -m 0644 "$source" "$target"
done < <(git -C "$root" ls-files -z -- src web)

find "$stage" -print0 | xargs -0 touch --no-dereference --date="@$epoch"
dpkg-deb --root-owner-group --build "$stage" "$out" >/dev/null
echo "$out"
