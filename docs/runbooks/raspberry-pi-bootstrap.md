# Raspberry Pi bootstrap

This runbook prepares the documented Raspberry Pi 5 and SSD for the shared platform. It assumes Raspberry Pi OS is
already booting from the T5 EVO and `/dev/sda2` is the existing ext4 root filesystem.

## Verify the host

```bash
uname -m
lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINTS,MODEL,TRAN
findmnt /
df -hT /
free -h
swapon --show
lsusb -t
```

The architecture baseline expects `aarch64`, the T5 EVO as the root disk, at least 200 GB free, active cooling, wired
Ethernet, and a stable 5 V / 5 A supply.

Enable SSD trimming after confirming the USB bridge reports discard support:

```bash
lsblk --discard
sudo systemctl enable --now fstrim.timer
```

Create platform-owned storage directories before Kubernetes:

```bash
sudo install -d -m 0755 /var/lib/platform/mysql
sudo install -d -m 0755 /var/lib/platform/minio
```

## Install the pinned K3s baseline

The initial tested target is K3s `v1.36.1+k3s1`, including its bundled Traefik controller. Review the K3s security
and compatibility notes before deliberately changing this pin.

```bash
curl -sfL https://get.k3s.io | \
  INSTALL_K3S_VERSION='v1.36.1+k3s1' \
  sh -s - server --write-kubeconfig-mode 0600
```

Configure `kubectl` for the administrator, then label the single storage node:

```bash
sudo kubectl label node "$(hostname)" home-platform/storage=true
sudo kubectl get nodes -o wide
```

Do not expose `/etc/rancher/k3s/k3s.yaml`. It is a cluster-administrator credential.

## Load locally built MinIO images

The platform does not use the obsolete prebuilt MinIO `latest` image. Build `images/minio` and `images/mc` for
`linux/arm64` from the `home-platform` repository:

```bash
docker buildx build --platform linux/arm64 \
  --tag home-platform/minio:RELEASE.2025-10-15T17-29-55Z \
  --output type=oci,dest=home-platform-minio-arm64.tar images/minio

docker buildx build --platform linux/arm64 \
  --tag home-platform/mc:RELEASE.2025-08-13T08-35-41Z \
  --output type=oci,dest=home-platform-mc-arm64.tar images/mc
```

Transfer the OCI archives to the Pi and import them:

```bash
sudo k3s ctr images import home-platform-minio-arm64.tar
sudo k3s ctr images import home-platform-mc-arm64.tar
sudo k3s ctr images list | grep home-platform
```

Continue with [the Kubernetes deployment guide](../../k8s/README.md). Reboot only after `kubectl get pods -A` is
healthy and the platform data paths have been verified.
