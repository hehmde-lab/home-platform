# Experimental Home Platform authorization

The opt-in `identity.authentik.enabled` path renders experimental authentik and PostgreSQL workloads and selects authentik ForwardAuth for Gugum when the gateway is also enabled. The PostgreSQL local directory must be provisioned with ownership for UID/GID 999; the server initialization script prepares a missing directory without changing an existing one. No credentials belong in values or Git.

On December 13, 2026, a local preview of this chart was deployed to the Pi as Helm release revision 14. It is not a published GHCR chart: the published chart must be updated before a registry-based setup can reproduce these changes. On that installation, a tailnet HTTPS request reached the gateway, a `gugum-users` member signed in with MFA and reached a temporary test service, a nonmember was denied, and an authenticated request with forged identity headers reached the test service with the real identity rather than the forged values. The temporary services have been removed; Gugum itself has not been deployed or tested. The Tailscale Service host required manual approval. Funnel was not enabled, and direct LAN access to the previously exposed Traefik ports was blocked in the tested configuration.

These checks do not establish that real Gugum API, CSRF, signed media, logout, backup restoration or administrator recovery works. Test those paths against the deployed application, and rehearse recovery of the Authentik Secret, immutable identity and PostgreSQL data together before relying on them. Recheck access and network boundaries after configuration or infrastructure changes.

The chart's optional `identity.authentik.bootstrap.automated` Job generates the authentik and PostgreSQL credentials in the `platform-authentik` Kubernetes Secret, initializes `akadmin`, and records its immutable authentik UID as the platform administrator. On initial bootstrap it sets the embedded outpost's host to the supplied HTTPS origin only if the host is blank or already matches; it preserves other outpost settings and refuses a conflicting host. Existing identities do not have their outpost settings rewritten on reruns; review an incorrect existing host through the Authentik administrator interface. It checks admission restrictions before creating credentials, reuses an existing Secret and subject, and refuses to replace missing credentials when the platform identity exists; if a partial bootstrap left an existing database, the provisioning Job fails on a credential mismatch rather than replacing the database password. Restrict access to the Secret and use Kubernetes Secret encryption; preserve the authentik Secret, installation identity and PostgreSQL data together, and test recovery. A recreated identity installation may not preserve application user identifiers.

`scripts/setup-home-platform.sh` initializes authentik through Helm, asking for a gateway name on first use or accepting `HOME_PLATFORM_GATEWAY_NAME`. It obtains the tailnet DNS suffix from the Tailscale operator and preserves an existing identity configuration. It does not enable the gateway. For a direct Helm deployment, explicitly enable authentik as below. First verify that `authorization.enabled` is false in the release's effective values. Replace the example origin with the exact future HTTPS gateway origin. This explicit upgrade preserves the existing values and waits for the database and bootstrap Jobs; it does not enable a gateway or expose authentik. Use the same registry configuration as setup:

```bash
sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml HELM_REGISTRY_CONFIG=/root/.config/helm/registry/config.json \
  helm upgrade home-platform oci://ghcr.io/hehmde-lab/home-platform/charts/home-platform \
  --namespace platform --reuse-values \
  --set identity.authentik.enabled=true --set identity.authentik.bootstrap.automated=true \
  --set-string identity.authentik.baseUrl=https://platform.example.ts.net \
  --wait --wait-for-jobs --timeout 25m
```

In a private terminal only, display the initial password with `sudo env KUBECONFIG=/etc/rancher/k3s/k3s.yaml kubectl -n platform get secret platform-authentik -o jsonpath='{.data.bootstrap-admin-password}' | base64 --decode; echo`. Restrict access to the terminal and Secret. The HTTPS origin is configuration, not proof that Tailscale, TLS or access policies are working. The bootstrap Job completed on the tested installation; other installations still require their own verification.

The bootstrap Job limits egress to DNS, PostgreSQL and the Kubernetes API. Helm discovers API Service and endpoint addresses when connected to a cluster; offline rendering requires explicit `identity.authentik.bootstrap.apiEndpoints` entries with `address` and `port`. Re-render the release after control-plane endpoint changes. The shared PostgreSQL bootstrap and network isolation still require end-to-end validation in a disposable cluster.

To bootstrap without exposing the gateway, set `identity.authentik.baseUrl` to the exact `https://` gateway origin, enable `identity.authentik.enabled` with `authorization.enabled` still false, and use a trusted administrator-only port-forward to `service/platform-authentik` port 9000 to complete authentik's initial setup. Configure `identity.authentik.smtp` for implicit TLS if email is required; provide `smtp-password` in the authentik Secret. Its egress rule limits SMTP by port, not destination. The worker receives a blueprint that creates `gugum-users` and `gugum-admins`, binds `gugum-users` to the Gugum single-application proxy provider, assigns it to the embedded outpost, and configures the default MFA validation stage to require TOTP enrollment. The member and nonmember browser checks above exercised this configuration on the tested installation; validate application, MFA enrollment and recovery on each installation. Blueprint application order is not guaranteed, so a failed dependency requires review and reapplication. This blueprint manages the embedded outpost's provider list and must be extended before adding more providers.

After authentik is initialized, verify the selected platform administrator's authentik UID and set the non-secret `platformBootstrap.administratorSubject` value using an operator-controlled Helm values file. The chart checks the UID format, not the selected identity, and creates an immutable, retained `platform-bootstrap` ConfigMap. It rejects changing or removing an existing subject and does not automatically adopt a standalone ConfigMap created by earlier setup scripts; preserve it and rehearse ownership migration. An application opts in through its generic chart and receives an immutable namespace-local copy. Only configured platform administrator groups may create, update or delete a ConfigMap with that reserved name. Enforce Kubernetes RBAC against policy/binding changes, impersonation and untrusted privileged identities; also restrict workload creation, edits and exec in protected application namespaces. Admission alone cannot protect an application from a user who can replace or reconfigure its workload. Verify the actual deployed controls before use. Changing or recovering this identity requires a tested administrator-led procedure for the immutable source, replicas and application ownership; do not silently regenerate it.

Set up an administrator with MFA and recovery, and confirm a user without the group is denied: authentik otherwise allows access when no application policy/group binding exists. After those steps, set `identity.authentik.policyConfigured=true` and enable the authorization gateway. This value is an operator acknowledgement, not proof of a working policy. Verify the exact provider, outpost, MFA, redirect, session and forwarded-header behavior before use. Do not deploy additional applications using the same hostname until their independent access policy is designed and verified. The existing API route and platform profile are being updated; integration remains incomplete.

This chart is not production-ready. Do not enable proxy-header authentication or expose applications until the security and integration gaps below are resolved and independently verified in a representative cluster. A rendered manifest does not prove that the CNI, admission policies, Traefik, or Tailscale enforce these boundaries.

### Stage Tailscale gateway isolation

On the supported K3s topology, `authorization.tailscale.enabled=true`, `authorization.tailscale.httpsIngress=true`, and `authorization.tailscale.isolationManaged=true` can be set while `authorization.enabled=false`. This creates a Tailscale ProxyGroup and labeled ProxyClass without an Ingress, configures the K3s Traefik chart's Service as ClusterIP, and permits ingress to Traefik's named `web` port only from that ProxyGroup's labeled pods in `tailscale`. Existing HelmChartConfig ownership or additive NetworkPolicies require operator review; Helm will not adopt an unrelated config automatically. Review the complete release diff, preserve existing values, and rehearse recovery before upgrading. Enabling this feature changes the shared Traefik Service and may interrupt existing LAN routes.

Confirm the K3s controller applied the override, Traefik has no external IP or NodePorts, the ProxyGroup uses the expected label, and no other policy permits broader ingress. From a separate LAN client test the previous public and NodePort addresses, and from a non-proxy pod test the Traefik Service. Both must be blocked. Test the Service from the actual ProxyGroup pod's network namespace using a restricted ephemeral diagnostic container, then remove that diagnostic by replacing the pod. Test the real CNI and firewall behavior; Kubernetes policies do not protect against node/root access or trusted identities able to modify labels, workloads, policies, admission or RBAC. These resources do not by themselves justify setting `isolationAcknowledged=true`.

The Traefik HelmChartConfig, ProxyClass and NetworkPolicy are retained on uninstall or rollback so that a Helm operation cannot silently reopen LAN access. To undo isolation, first disable and remove the gateway Ingress and verify no protected routes remain; only then deliberately remove the retained resources and allow K3s to reconcile the prior Traefik configuration. Verify the intended recovery access and that no Tailscale gateway remains reachable before restoring a LoadBalancer.

## Legacy Authelia reference

The remaining instructions describe the earlier Authelia gateway, not the new authentik path. They are retained as historical context and must not be used to configure the authentik identity backend or Gugum identity headers.

## Tailscale domain mode (experimental)

To use a Tailscale `ts.net` name without owning DNS or separately installing TLS certificates, the opt-in L7 mode sends requests through a Tailscale HTTPS ingress to Traefik, then to the same Authelia-protected routes. The Tailscale ingress terminates TLS and obtains its certificate; Traefik receives HTTP inside the cluster. The client must have Tailscale access, including on the LAN. MagicDNS and HTTPS must be enabled in the tailnet, and the tailnet policy must allow intended clients to reach the gateway; Funnel is not configured. Certificates expose hostnames in Certificate Transparency logs and first connection can take time. See [Tailscale ingress](https://tailscale.com/docs/kubernetes-operator/ingress) and [HTTPS](https://tailscale.com/docs/how-to/set-up-https-certificates).

**Acknowledge isolation only after making Traefik's `web` entrypoint unreachable from all untrusted sources.** The K3s-bundled Traefik ServiceLB and host ports may expose it on the LAN and may bypass pod NetworkPolicy; remove those exposures using the K3s HelmChartConfig and host firewall for the actual pinned release, allow the Tailscale proxy to reach the internal web Service, and verify against actual node, pod, Service and LAN paths. Never trust all forwarded headers or broadly trust a pod CIDR. The chart forces the external scheme and host for gateway routing, but does not itself isolate Traefik, encrypt the in-cluster HTTP hop, or prove forwarded-header behavior. Treat node root, cluster administrators and privileged workloads as trusted. Validate the Tailscale proxy, Traefik, CNI, admission and controller behavior before use. Keep the gateway disabled if isolation cannot be established.

An operator-owned values file can use the following values (replace the tailnet name):

```yaml
authorization:
  enabled: true
  domain: platform-gateway.tail1234.ts.net
  authHost: platform-gateway.tail1234.ts.net
  tailscale:
    enabled: true
    httpsIngress: true
    isolationAcknowledged: true
    hostname: platform-gateway
    tags: tag:k8s
```

The TLS Secret and externally managed DNS-01 certificate described below are **not used in this mode**. The rest of the SMTP, Authelia user and credential Secrets, database, RBAC, policies and security prerequisites still apply. Set Gugum's public origin and Silo CORS to `https://platform-gateway.tail1234.ts.net`; set its logout URL to `https://platform-gateway.tail1234.ts.net/authelia/logout`. The portal is at `/authelia`. Confirm the hostname reported by Tailscale exactly matches `authorization.domain` before use; DNS suffix, Tailscale operator permissions and proxy-group behavior depend on your tailnet configuration. Tailscale certificate renewal depends on traffic: monitor expiration and confirm renewal; avoid repeatedly rebuilding proxies because public CA rate limits apply. Tailscale alone does not replace Authelia or Gugum object authorization.

Test signed uploads and downloads end-to-end; no middleware may rewrite signed Host, query, method, or body. Test forbidden users, unknown methods, spoofed host/forwarded and identity headers, direct Traefik access, logout and login, API 401/403, and CNI bypasses. Static chart rendering is not a substitute. The following custom-domain setup remains applicable only to the original TCP/TLS mode; follow its Secret and other application instructions as noted above.

When `authorization.enabled` is true, the Home Platform chart creates Authelia, Redis, a PostgreSQL provisioning Job, Traefik routes and middleware, ingress isolation, route/network admission controls and an optional Tailscale ProxyGroup. The application chart must not create its own ingress or Tailscale ingress. The gateway strips `/gugum` from UI/API paths only after authorization; `/media` is a separate signed-capability route to Silo.

Before installing, the operator needs:

* A controlled domain and split DNS for the domain and its auth subdomain, a valid TLS certificate covering both names, and a `kubernetes.io/tls` Secret of the same name in both `platform` and `gugum`. Certificate issuance and renewal are not provided here.
* A working authenticated SMTP service. Supply its submission URL, sender and username as chart values; its password is supplied through a Secret. Authelia requires notifications for two-factor registration. Configure users' verified email addresses.
* The `platform-postgres-admin` Secret with `POSTGRES_PASSWORD`; `platform-authelia` Secret with `session_secret`, `storage_encryption_key`, `postgres_password`, `redis_password`, `jwt_secret` and `smtp_password` keys; `platform-authelia-users` Secret with `users.yml`; and `platform-redis` Secret with a `redis.conf` key. Provision all out of band. Generate distinct strong random secrets; `postgres_password` must be alphanumeric. Configure `redis.conf` to bind port 6379, disable persistence, and require the same strong password as `redis_password`. Restrict Kubernetes Secret access and back up the user file, database and encryption keys securely.
* Authelia's user file must use unique, never-reused opaque usernames, password hashes, verified email addresses and `gugum-users` group membership. It is mounted read-only; manage password resets and users through the operator-owned Secret and restart the deployment after changes. No user is automatically given Gugum access or ownership.
* A Tailscale operator with ProxyGroup support and tailnet tag ownership, grants and auto-approvers configured. `authorization.tailscale.enabled=true` creates a single TCP proxy for the Traefik secure port; verify selector, port and tailnet DNS against the installed K3s and Tailscale versions. No Funnel is configured.

Supply non-secret `authorization.domain`, `authorization.authHost`, `authorization.tlsSecretName` and `authorization.smtp.address`, `authorization.smtp.sender`, `authorization.smtp.username` values, then render with `helm template` before installation. The chart assumes the `platform` and `gugum` namespaces already exist. It defaults to `system:masters` as the only group permitted to alter routing resources globally or networking resources in the protected namespaces; set `authorization.gatewayAdminGroups` to the actual operator identity groups. Ensure the administrator performing upgrades and recovery matches this list. Kubernetes RBAC must separately prevent untrusted users changing the admission policies, bindings, secrets, namespace labels, Traefik configuration, system workloads, and protected Deployments. Validate controller identities and operational procedures before applying admission.

For an operator-owned values file `gateway-values.yaml` (stored outside the repository), non-secret fields take this shape:

```yaml
authorization:
  enabled: true
  domain: lab.example.com
  authHost: auth.lab.example.com
  tlsSecretName: platform-tls
  smtp:
    address: submissions://smtp.example.com:465
    port: 465
    sender: auth@example.com
    username: auth@example.com
  tailscale:
    enabled: true
    tags: tag:platform-gateway
```

Render with `helm template platform ./helm/home-platform --namespace platform -f gateway-values.yaml`. The existing application chart supplies per-application PostgreSQL and Silo ingress policies when Gugum's database and media provisioning are enabled. Keep those declarations enabled and install the shared services and restricted application credentials before relying on the gateway.

For a fresh installation, after the outstanding security work below is completed and reviewed:

1. Install pinned K3s and its Traefik controller, and install the Tailscale operator. Create `platform` and `gugum` namespaces. Provision the platform PostgreSQL and Silo administrator Secrets and any registry pull Secrets using the existing platform deployment procedure. Prepare Home Platform values with Silo CORS limited to `https://lab.example.com`. In a separate protected directory, prepare the Authelia user file, credential files, Redis config and certificate/key files. Keep them out of Git and shell history.
2. Create the two matching TLS Secrets for `lab.example.com` and `auth.lab.example.com`. Create `platform-authelia` from the six individually named credential files, `platform-authelia-users` from `users.yml`, and `platform-redis` from `redis.conf`. For example, with `privateDir` set to a secure directory containing those filenames:

   ```bash
   kubectl -n platform create secret generic platform-authelia \
     --from-file=session_secret="$privateDir/session_secret" \
     --from-file=storage_encryption_key="$privateDir/storage_encryption_key" \
     --from-file=postgres_password="$privateDir/postgres_password" \
     --from-file=redis_password="$privateDir/redis_password" \
     --from-file=jwt_secret="$privateDir/jwt_secret" \
     --from-file=smtp_password="$privateDir/smtp_password"
   kubectl -n platform create secret generic platform-authelia-users --from-file=users.yml="$privateDir/users.yml"
   kubectl -n platform create secret generic platform-redis --from-file=redis.conf="$privateDir/redis.conf"
   kubectl -n platform create secret tls platform-tls --cert="$privateDir/tls.crt" --key="$privateDir/tls.key"
   kubectl -n gugum create secret tls platform-tls --cert="$privateDir/tls.crt" --key="$privateDir/tls.key"
   ```

3. Supply `gateway-values.yaml`, then install with `helm upgrade --install platform ./helm/home-platform -n platform -f gateway-values.yaml --wait --wait-for-jobs --timeout 10m`. The database Job creates the `authelia` database and grants its dedicated account rights only on that database. Configure LAN and tailnet DNS for both names, Tailscale grants, certificate renewal for both Secret copies, and a tested out-of-band administrator recovery path. Check email enrollment and second factor.
4. Create the `gugum-backend-secret` in `gugum` with `GUGUM_BOOTSTRAP_OWNER_SUBJECT` set to the first owner's exact Authelia username and `GUGUM_BOOTSTRAP_OWNER_EMAIL` set to their verified email. Override Gugum's `GUGUM_PUBLIC_ORIGIN` and `GUGUM_MEDIA_PUBLIC_ENDPOINTS` to `https://lab.example.com` and `GUGUM_LOGOUT_URL` to `https://auth.lab.example.com/logout`; configure the same browser origin in Silo CORS. Install Gugum using its `platform-values.yaml` and the shared application chart with database and media provisioning enabled. Its route list and Tailscale ingress must remain disabled. Confirm the owner is linked and explicitly link additional users before granting access.
5. Perform the acceptance tests in the architecture design before admitting traffic. Test authorization denial, header spoofing, direct Service and alternate routes, certificate validity, policy outage, MFA, CSRF, signed media and backup restoration from both networks. Do not expose routes until those tests pass.

The chart restricts Gugum egress to DNS, PostgreSQL and Silo; Authelia egress is limited to DNS, PostgreSQL, Redis and the configured SMTP port (default 465). SMTP egress is port-restricted, not destination-restricted; use a stable gateway or CNI-specific policy to narrow it further. Set `authorization.smtp.port` to the port in the submission URL. Existing additive NetworkPolicies can broaden these rules. API 401/403 responses use a platform-owned JSON error service; test middleware ordering and error behavior against the pinned Traefik and Authelia versions. This replaces backend 401/403 response bodies with a generic error while retaining the status code.

Admission policies restrict workload and ConfigMap edits in protected namespaces to gateway administrators. Only configured controller identities and administrators may create or update Pods, ReplicaSets and Jobs there. Pod/Service proxy, exec, attach and port-forward connections require an administrator. Secret writes require an administrator, except that the dedicated Gugum provisioning account may create its own named application Secret. Outside `authorization.trustedSystemNamespaces`, the policies reject host namespaces, hostPath, host ports, added capabilities and privileged containers and require each container, including init and ephemeral containers, to drop `NET_RAW` or `ALL` and disable privilege escalation. The default trusted controller names are K3s assumptions: verify them against the actual cluster and explicitly configure `authorization.workloadControllerUsers` if they differ. Lock down the exempt system namespaces with Kubernetes RBAC.

Admission does not intercept Secret reads or prevent an administrator from changing or deleting the admission objects. Kubernetes RBAC must deny untrusted identities access to Secrets, impersonation, policy/binding edits, namespace labels, platform/system workloads, service account token creation, and RBAC grants that would let them perform those actions. Pods using runtime-default capabilities are not equivalent to restricted Pod Security. Verify the CEL policies are accepted and that controller service accounts and recovery operations work before using this as a boundary.

Outstanding security and implementation work: verify policies do not combine with broader additive policies; enforce DNS-01 certificate lifecycle and query-string-safe access logging; validate Authelia configuration, Redis authentication and SMTP/MFA enrollment with the selected images; and test header spoofing, all alternative entry points, and actual Traefik/CNI/Tailscale behavior. The chart only creates policies; it cannot establish that they work. The default user-file Secret and SMTP email setup also require a tested enrollment and recovery procedure. Existing platform-wide Silo and PostgreSQL policies may admit more traffic than this chart and must be reviewed.

The image pins intentionally use Authelia 4.39.28 (newer than the design's candidate 4.39.24), Redis 7.4.12 (newer than 7.4.8, which precedes published security fixes), and the NGINX-maintained unprivileged 1.30.9 image from its current GHCR repository. Review current advisories, image digests and ARM64 manifests before each deployment; version tags alone do not prove a particular image is free of vulnerabilities. References: [Authelia releases](https://github.com/authelia/authelia/releases), [Redis security advisories](https://github.com/redis/redis/security/advisories), and [NGINX unprivileged image](https://github.com/nginx/docker-nginx-unprivileged).
