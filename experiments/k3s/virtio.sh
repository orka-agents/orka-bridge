#!/bin/sh
set -eu
test "$#" -eq 1
root=$1
test "$root" != /
test ! -L "$root"
test "$(realpath "$root")" = "$root"
mountpoint -q "$root"
test "$(stat -c %d "$root")" != "$(stat -c %d /)"
case "$(findmnt -n -o SOURCE -M "$root")" in
    /dev/loop[0-9]*) ;;
    *) exit 1 ;;
esac
test -f "$root/.bridge-disposable-lab"
test ! -L "$root/.bridge-disposable-lab"
test ! -s "$root/etc/machine-id"
test ! -e "$root/var/lib/bridge/identity.json"
test ! -e "$root/var/lib/bridge/k3s-lab"
test -x "$root/opt/bridge/k3s-lab/k3s"
test -s "$root/etc/initramfs-tools/hooks/bridge-state"
chroot "$root" /bin/sh -eu <<'GUEST'
release=6.12.95+deb12-arm64
tree="/usr/lib/modules/$release/kernel"
test -s "/boot/vmlinuz-$release"
test -s "/boot/initrd.img-$release"
test -s "$tree/drivers/net/virtio_net.ko.xz"
test -s "$tree/drivers/block/virtio_blk.ko.xz"
test -s "$tree/fs/ext4/ext4.ko.xz"
test ! -e /etc/initramfs-tools/conf.d/bridge-virtio
for dir in drivers/net/ethernet drivers/net/wireless drivers/net/usb drivers/media drivers/gpu drivers/infiniband drivers/iio drivers/scsi drivers/usb sound; do
    if test -d "$tree/$dir"; then
        find "$tree/$dir" -type f -name '*.ko.xz' -delete
    fi
done
depmod -a "$release"
printf 'MODULES=list\n' > /etc/initramfs-tools/conf.d/bridge-virtio
printf '\nvirtio_blk\nvirtio_net\next4\ncrc32c_generic\n' >> /etc/initramfs-tools/modules
update-initramfs -u -k "$release"
files=$(lsinitramfs "/boot/initrd.img-$release")
for module in virtio_blk virtio_net ext4; do
    printf '%s\n' "$files" | grep -Fq "/$module.ko"
done
printf '%s\n' "$files" | grep -Fq 'usr/lib/bridge/bridge-guest'
GUEST
rm "$root/.bridge-disposable-lab"
