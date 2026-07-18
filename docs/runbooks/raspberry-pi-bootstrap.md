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
  sh -s - server --write-kubeconfig-mode 0600 --tls-san hehmde-pi.local
```

Configure `kubectl` for the administrator, then label the single storage node:

```bash
sudo kubectl label node "$(hostname)" home-platform/storage=true
sudo kubectl get nodes -o wide
```

Do not expose `/etc/rancher/k3s/k3s.yaml`. It is a cluster-administrator credential.

## Load locally built MinIO images

The platform does not use the obsolete prebuilt MinIO `latest` image. Build `images/minio`, `images/mc`, and the
shell-capable Kubernetes helper `images/kubectl` for `linux/arm64` from the `home-platform` repository:

```bash
docker buildx build --platform linux/arm64 \
  --tag home-platform/minio:RELEASE.2025-10-15T17-29-55Z \
  --output type=oci,dest=home-platform-minio-arm64.tar images/minio

docker buildx build --platform linux/arm64 \
  --tag home-platform/mc:RELEASE.2025-08-13T08-35-41Z \
  --output type=oci,dest=home-platform-mc-arm64.tar images/mc

docker buildx build --platform linux/arm64 \
  --tag home-platform/kubectl:v1.32.3 \
  --output type=oci,dest=home-platform-kubectl-arm64.tar images/kubectl
```

Transfer the OCI archives to the Pi and import them:

```bash
sudo k3s ctr images import home-platform-minio-arm64.tar
sudo k3s ctr images import home-platform-mc-arm64.tar
sudo k3s ctr images import home-platform-kubectl-arm64.tar
sudo k3s ctr images list | grep home-platform
```

## Deploy the platform from a PC

Use this procedure after the Pi has completed the preceding bootstrap. Run the commands from a checkout of the
`home-platform` repository on your PC. Replace `<pi-user>` and `<pi-host>` with the SSH user and stable Pi hostname
or LAN address. The copied K3s kubeconfig is a cluster-administrator credential: keep it in a protected local
directory and never commit or share it.

1. Copy the kubeconfig over SSH, point it at the Pi instead of loopback, and verify access. On Windows PowerShell:

   ```powershell
   $platformKubeconfig = Join-Path $env:USERPROFILE ".kube\home-platform.yaml"
   New-Item -ItemType Directory -Force (Split-Path $platformKubeconfig) | Out-Null
   ssh <pi-user>@<pi-host> "sudo cat /etc/rancher/k3s/k3s.yaml" | Set-Content -Encoding utf8 $platformKubeconfig
   (Get-Content -Raw $platformKubeconfig).Replace('https://127.0.0.1:6443', 'https://<pi-host>:6443') | Set-Content -Encoding utf8 $platformKubeconfig
   kubectl --kubeconfig $platformKubeconfig get nodes -o wide
   ```

   If the connection is refused, confirm that TCP port `6443` is reachable only from your trusted LAN and that the
   host used in the replacement is valid for the K3s server certificate. Do not expose the Kubernetes API publicly.

   For an existing K3s installation whose certificate has the short host name (for example `hehmde-pi`) but not the
   `.local` name, keep the reachable server address and add a TLS verification name to the kubeconfig instead:

   ```powershell
   (Get-Content -Raw $platformKubeconfig).Replace('server: https://<pi-host>:6443', "server: https://<pi-host>:6443`n    tls-server-name: <certificate-hostname>") | Set-Content -Encoding utf8 $platformKubeconfig
   kubectl --kubeconfig $platformKubeconfig get nodes -o wide
   ```

   For this Pi, use `<pi-host>` as `hehmde-pi.local` and `<certificate-hostname>` as `hehmde-pi`. For a permanent
   solution, add the desired LAN name under `tls-san:` in `/etc/rancher/k3s/config.yaml` and rotate the `api-server`
   certificate during a maintenance window before changing the kubeconfig back.

2. Build the pinned ARM64 MinIO, `mc`, and shell-capable `kubectl` helper images on the PC, copy the OCI archives to
   the Pi, then import them into K3s:

   ```powershell
   docker buildx build --platform linux/arm64 --tag home-platform/minio:RELEASE.2025-10-15T17-29-55Z --output type=oci,dest=home-platform-minio-arm64.tar images/minio
   docker buildx build --platform linux/arm64 --tag home-platform/mc:RELEASE.2025-08-13T08-35-41Z --output type=oci,dest=home-platform-mc-arm64.tar images/mc
   docker buildx build --platform linux/arm64 --tag home-platform/kubectl:v1.32.3 --output type=oci,dest=home-platform-kubectl-arm64.tar images/kubectl
   scp .\home-platform-minio-arm64.tar .\home-platform-mc-arm64.tar .\home-platform-kubectl-arm64.tar <pi-user>@<pi-host>:/tmp/
   ssh <pi-user>@<pi-host> "sudo k3s ctr images import /tmp/home-platform-minio-arm64.tar && sudo k3s ctr images import /tmp/home-platform-mc-arm64.tar && sudo k3s ctr images import /tmp/home-platform-kubectl-arm64.tar && rm /tmp/home-platform-minio-arm64.tar /tmp/home-platform-mc-arm64.tar /tmp/home-platform-kubectl-arm64.tar"
   ```

3. Create the platform administrator Secrets yourself through the approved secret-management process. The Helm chart
   expects `platform-mysql-admin` (`MYSQL_ROOT_PASSWORD`) and `platform-minio-admin` (`MINIO_ROOT_USER`,
   `MINIO_ROOT_PASSWORD`) in the `platform` namespace. Create that namespace first with
   `kubectl --kubeconfig $platformKubeconfig create namespace platform --dry-run=client -o yaml | kubectl --kubeconfig $platformKubeconfig apply -f -`.
   Do not pass secret values to Helm. If you are not using an external secret manager yet, create the two Secrets
   from values you supply through a protected prompt:

   ```powershell
   $mysqlRootPassword = Read-Host 'MySQL root password' -AsSecureString
   $minioRootUser = Read-Host 'MinIO root user' -AsSecureString
   $minioRootPassword = Read-Host 'MinIO root password' -AsSecureString
   function ConvertTo-Plaintext([Security.SecureString] $value) {
     $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($value)
     try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
     finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
   }
   $mysqlRootPasswordText = ConvertTo-Plaintext $mysqlRootPassword
   $minioRootUserText = ConvertTo-Plaintext $minioRootUser
   $minioRootPasswordText = ConvertTo-Plaintext $minioRootPassword

   kubectl --kubeconfig $platformKubeconfig create secret generic platform-mysql-admin -n platform --from-literal=MYSQL_ROOT_PASSWORD=$mysqlRootPasswordText --dry-run=client -o yaml | kubectl --kubeconfig $platformKubeconfig apply -f -
   kubectl --kubeconfig $platformKubeconfig create secret generic platform-minio-admin -n platform --from-literal=MINIO_ROOT_USER=$minioRootUserText --from-literal=MINIO_ROOT_PASSWORD=$minioRootPasswordText --dry-run=client -o yaml | kubectl --kubeconfig $platformKubeconfig apply -f -
   Remove-Variable mysqlRootPassword,mysqlRootPasswordText,minioRootUser,minioRootUserText,minioRootPassword,minioRootPasswordText
   ```

   The prompts do not echo values or add them to PowerShell history. The plaintext values exist briefly in local
   process memory and are passed to `kubectl`; run this only on your trusted PC. Re-running the commands updates the
   named Secrets with the values you enter.

4. Install the platform without application ingress until Gugum’s Service and TLS Secrets exist:

   ```powershell
   helm upgrade --install home-platform .\helm\home-platform --kubeconfig $platformKubeconfig --namespace platform --set ingress.enabled=false --wait --timeout 10m
   kubectl --kubeconfig $platformKubeconfig rollout status deployment/mysql -n platform --timeout=300s
   kubectl --kubeconfig $platformKubeconfig rollout status deployment/minio -n platform --timeout=300s
   kubectl --kubeconfig $platformKubeconfig get pods,pv,pvc -A
   ```

5. Build and deploy Gugum from its repository using `helm/gugum`, then enable platform ingress with the same
   `home-platform` release:

   ```powershell
   helm upgrade home-platform .\helm\home-platform --kubeconfig $platformKubeconfig --namespace platform --reuse-values --set ingress.enabled=true --wait --timeout 10m
   kubectl --kubeconfig $platformKubeconfig get ingress -A
   ```

   Before enabling the public routes, provide `hehmde-com-tls` in `gugum` and `media-hehmde-com-tls` in `platform`.
   Reboot only after `kubectl --kubeconfig $platformKubeconfig get pods -A` is healthy and the platform data paths
   have been verified.
