# Android emulator PCM capture fixture

The module applies only to the disposable Android 15 AVD used for recording QA.
The Android application package continues to use the device's normal audio stack.
The workflow patches the logical vendor volume in a scratch copy of the pinned
system image and checks the module hash from inside the booted guest.

The source base is Android Common Kernel commit
[dd9c02ccfe27152c269eec860e74f845b94647e9](https://android.googlesource.com/kernel/common/+/dd9c02ccfe27152c269eec860e74f845b94647e9).
The corresponding capture changes are in [virtio-capture.patch](virtio-capture.patch)
under the kernel source files' GPL terms.

The tested module was built as x86_64 with Android Clang r510928 (11368308)
against the API 35 x86_64 default revision 2 `6.6.30-android15-8-gdd9c02ccfe27-ab11987101`
kernel, with the stock generated headers, CFI configuration and symbol versions.
Apply the patch to the kernel base, prepare a Kbuild tree with the matching
kernel's generated headers and `Module.symvers`, and build
`make ARCH=x86 LLVM=1 M=sound/virtio CONFIG_SND_VIRTIO=m modules`.
The checked-in module has debug sections stripped.

The stock driver can miss a full ring of capture progress when period callbacks
coalesce, leaving the RX queue empty. The patch limits unreported submissions
to less than one full ring and keeps independent submitted, completed, published,
and app-consumed positions. The 8 ms × 4 buffer fixture delivered a 997 Hz sample
for two five-second captures with the patched driver. The locked Android recording
test checks the full MP4 independently.
