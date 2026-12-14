#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

static void stop(void) {
    reboot(RB_POWER_OFF);
    _exit(1);
}

static void directory(const char *path) {
    if (mkdir(path, 0755) && errno != EEXIST) stop();
}

static void filesystem(const char *name, const char *path, unsigned long flags) {
    directory(path);
    if (mount(name, path, name, flags, NULL)) stop();
}

static void link_to(const char *path, const char *name) {
    if (symlink(path, name)) stop();
}

static void expect(const char *path, const char *value) {
    for (int i = 0; i < 500; i++) {
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd >= 0) {
            char buf[128] = {0};
            ssize_t n = read(fd, buf, sizeof(buf) - 1);
            close(fd);
            if (n <= 0) stop();
            buf[strcspn(buf, "\n")] = 0;
            if (strcmp(buf, value)) stop();
            return;
        }
        usleep(10000);
    }
    stop();
}

static void control_port(void) {
    for (int i = 0; i < 500; i++) {
        DIR *ports = opendir("/sys/class/virtio-ports");
        if (ports) {
            struct dirent *item;
            while ((item = readdir(ports))) {
                if (strncmp(item->d_name, "vport", 5)) continue;
                char path[512], buf[128] = {0};
                snprintf(path, sizeof(path), "/sys/class/virtio-ports/%s/name", item->d_name);
                int fd = open(path, O_RDONLY | O_CLOEXEC);
                if (fd < 0) continue;
                ssize_t n = read(fd, buf, sizeof(buf) - 1);
                close(fd);
                if (n <= 0) continue;
                buf[strcspn(buf, "\n")] = 0;
                if (strcmp(buf, "ai.orka.bridge.control")) continue;
                snprintf(path, sizeof(path), "/dev/%s", item->d_name);
                struct stat info;
                if (lstat(path, &info) || !S_ISCHR(info.st_mode) || info.st_uid || chmod(path, 0600)) stop();
                snprintf(path, sizeof(path), "../%s", item->d_name);
                link_to(path, "/dev/virtio-ports/ai.orka.bridge.control");
                closedir(ports);
                return;
            }
            closedir(ports);
        }
        usleep(10000);
    }
    stop();
}

int main(void) {
    if (getpid() != 1) return 1;
    filesystem("devtmpfs", "/dev", MS_NOSUID);
    filesystem("proc", "/proc", MS_NOEXEC | MS_NOSUID | MS_NODEV);
    filesystem("sysfs", "/sys", MS_NOEXEC | MS_NOSUID | MS_NODEV);
    filesystem("tmpfs", "/run", MS_NODEV | MS_NOSUID);
    expect("/sys/block/vda/serial", "bridge-os");
    expect("/sys/block/vdb/serial", "bridge-state");
    expect("/sys/block/vdc/serial", "bridge-staging");
    directory("/dev/disk");
    directory("/dev/disk/by-id");
    directory("/dev/virtio-ports");
    link_to("../../vdb", "/dev/disk/by-id/virtio-bridge-state");
    control_port();
    directory("/root");
    if (mount("/dev/vda", "/root", "ext4", 0, NULL)) stop();
    link_to("root/usr", "/usr");
    link_to("usr/bin", "/bin");
    link_to("usr/sbin", "/sbin");
    link_to("usr/lib", "/lib");
    link_to("root/etc", "/etc");
    pid_t child = fork();
    if (child < 0) stop();
    if (!child) {
        execl("/usr/lib/bridge/bridge-guest", "bridge-guest", "--early", NULL);
        _exit(1);
    }
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) stop();
    execl("/sbin/switch_root", "switch_root", "/root", "/sbin/init", NULL);
    stop();
}
