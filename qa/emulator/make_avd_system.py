"""Replace the VirtIO PCM module in the pinned AVD's logical vendor partition."""

import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


SYSTEM_SHA256 = "8d7b29ad96c15adb663a5a8ced7f3ea40552019626f6a4420c54dc061f569970"
KERNEL_SHA256 = "a204606cf2f458540c5437e9ba804b5012acf0a2916d00f099a03e1e553e697e"
# The pinned system.img contains a GPT super partition at sector 4096.
# Its logical vendor volume is one linear extent at super sector 2863104.
VENDOR_PARTITION_OFFSET = (4_096 + 2_863_104) * 512
VENDOR_PARTITION_BYTES = 210_896 * 512
MODULE_PATH = "/lib/modules/virtio_snd.ko"


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def debugfs(image, *arguments):
    return subprocess.run(["debugfs", *arguments, str(image)], check=True, text=True,
                          stdout=subprocess.PIPE).stdout


def make_avd_system(image, module, target):
    source = image / "system.img"
    if digest(source) != SYSTEM_SHA256 or digest(image / "kernel-ranchu") != KERNEL_SHA256:
        raise ValueError("Expected the API 35 default x86_64 revision 2 system image and kernel.")

    with TemporaryDirectory(prefix="timercam-vendor-") as directory:
        work = Path(directory)
        partition = work / "vendor.ext4"
        with source.open("rb") as stock:
            stock.seek(VENDOR_PARTITION_OFFSET)
            partition.write_bytes(stock.read(VENDOR_PARTITION_BYTES))

        local_module = work / "virtio_snd.ko"
        shutil.copyfile(module, local_module)

        attribute = work / "selinux"
        debugfs(partition, "-R", f"ea_get -f {attribute} {MODULE_PATH} security.selinux")
        if attribute.read_bytes() != b"u:object_r:vendor_file:s0\0":
            raise ValueError("Unexpected SELinux label on the original VirtIO module.")

        script = work / "update.txt"
        script.write_text(
            f"rm {MODULE_PATH}\n"
            f"write {local_module} {MODULE_PATH}\n"
            f"set_inode_field {MODULE_PATH} uid 0\n"
            f"set_inode_field {MODULE_PATH} gid 0\n"
            f"set_inode_field {MODULE_PATH} mode 0100644\n"
            f"ea_set -f {attribute} {MODULE_PATH} security.selinux\n",
            encoding="ascii",
        )
        debugfs(partition, "-w", "-f", str(script))

        readback = work / "readback.ko"
        label = work / "readback.selinux"
        debugfs(partition, "-R", f"dump {MODULE_PATH} {readback}")
        debugfs(partition, "-R", f"ea_get -f {label} {MODULE_PATH} security.selinux")
        stat = debugfs(partition, "-R", f"stat {MODULE_PATH}")
        if (digest(readback) != digest(module) or label.read_bytes() != attribute.read_bytes()
                or "Mode:  0644" not in stat or "User:     0   Group:     0" not in stat):
            raise ValueError(f"Replacement module verification failed.\n{stat}")
        subprocess.run(["e2fsck", "-fn", str(partition)], check=True)
        if partition.stat().st_size != VENDOR_PARTITION_BYTES:
            raise ValueError("The vendor partition geometry changed.")

        with target.open("xb") as output, source.open("rb") as stock:
            shutil.copyfileobj(stock, output, length=4 * 1024 * 1024)
            output.seek(VENDOR_PARTITION_OFFSET)
            with partition.open("rb") as patched:
                shutil.copyfileobj(patched, output, length=1024 * 1024)
    print(f"Verified {target.name} with VirtIO module SHA-256 {digest(module)}")


if __name__ == "__main__":
    make_avd_system(*map(Path, sys.argv[1:]))
