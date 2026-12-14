#!/bin/sh
set -eu
test "$#" -eq 3
root=$1
payload=$2
script=$3
test -f "$root/.bridge-disposable-lab"
test ! -L "$root/.bridge-disposable-lab"
test ! -L "$payload"
test -s "$script"
test "$(sha256sum "$payload" | cut -d' ' -f1)" = 67f667731ade9c5d29fc3cc8feb5de6b8de259eb8d403eccddd29bd0f825ed66
test "$root" != /
test ! -L "$root"
test "$(realpath "$root")" != /
mountpoint -q "$root"
test "$(stat -c %d "$root")" != "$(stat -c %d /)"
case "$(findmnt -n -o SOURCE -M "$root")" in
    /dev/loop[0-9]*) ;;
    *) exit 1 ;;
esac
test ! -s "$root/etc/machine-id"
test ! -e "$root/var/lib/bridge/identity.json"
test ! -e "$root/var/lib/bridge/bootstrap.json"
bundle="$root/opt/bridge/bundle"
test -s "$bundle/tools/helm"
test -f "$root/usr/lib/bridge/bridge-guest"
test ! -e "$root/usr/sbin/policy-rc.d"
test ! -e "$root/opt/bridge/k3s-lab"
test "$(sha256sum "$bundle/inputs.json" | cut -d' ' -f1)" = 81dfe5af37e9c3821dc171c7b3291a9a15d65fe0686bb9b60fd8f1d035ced4ae
lab="$root/opt/bridge/k3s-lab"
mkdir "$lab"
tar -xf "$payload" -C "$lab" k3s system.tar images.json values.json chart.tgz
printf '#!/bin/sh\nexit 101\n' > "$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
DEBIAN_FRONTEND=noninteractive chroot "$root" dpkg --purge docker.io containerd runc tini
rm "$root/usr/sbin/policy-rc.d"
rm "$bundle/node.docker.tar" "$bundle"/components/*.oci.tar
for tool in kind kmx kubectl; do
    rm "$bundle/tools/$tool" "$root/usr/local/bin/$tool"
done
sed -i 's/ docker.service containerd.service//g' "$root/etc/systemd/system/bridge-infrastructure.service"
install -m 0644 "$script" "$root/opt/bridge/guest/lifecycle.py"
rm "$root/.bridge-disposable-lab"
