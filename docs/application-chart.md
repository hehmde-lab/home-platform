# Application chart

Use [`scripts/setup-application.sh`](../scripts/setup-application.sh) for every application installation and update. It manages one `application` release per app using its own non-secret `platform-values.yaml`. A trusted operator reviews the full release because it can create Jobs, policies and registration resources outside the app namespace.

[Default values](../helm/application/values.yaml) · [Templates](../helm/application/templates) · [Naming conventions](../helm/application/README.md) · [Complete example and installation](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md)

## Start with one component

The [sample values file](examples/application-values.yaml) defines an API with PostgreSQL, a private Silo bucket and a non-secret log setting.

For a local rendering check, save the following as `../example-app/platform-values.yaml` relative to the `home-platform` checkout. An empty values file creates no workloads. The release name supplies the application name in the default image path. Pin a reviewed digest before installation.

```yaml
components:
  web:
    probes: web
```

```sh
values=../example-app/platform-values.yaml
helm lint ./helm/application -n example-app -f "$values"
helm template example-app ./helm/application -n example-app -f "$values"
```

Expect an `example-app-web` Deployment using `ghcr.io/hehmde-lab/example-app/web:latest` and a ClusterIP Service. Requests on Service port 80 reach container port 8080. The [onboarding example](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) adds an API, runtime configuration, PostgreSQL, Silo and a staged gateway.

## Implemented resources and options

| Values | Effect |
| --- | --- |
| `components.<name>` | Each lowercase DNS label creates a Deployment and Service named `<release>-<name>` by default. The container port is named `http`. Select `probes: web` or `probes: spring` for standard HTTP checks, or specify Kubernetes probes. Set resources and scheduling as needed. |
| `components.<name>.cronJob` | This block selects a [scheduled component](../helm/application/README.md#scheduled-components) with a CronJob and no Service or routes. Supply `schedule` and `timeZone`. |
| `components.<name>.config` | Choose [platform variable groups](../helm/application/README.md#component-configuration) with `uses` and add non-secret scalars under `env`. Omit the block for a component that needs neither. Use component-level Kubernetes `env[].valueFrom` for additional Secret references. |
| `componentDefaults` and `containerSecurityContext` | Defaults include one replica, ports 80 and 8080, `runAsNonRoot: true`, all capabilities dropped, runtime-default seccomp and no privilege escalation. Component fields override matching defaults. Workloads disable automatic ServiceAccount token mounting. |
| `imageRepositoryRoot` | Defaults to `ghcr.io/hehmde-lab`. Repositories default to `<root>/<app>/<component>`. `image.digest` takes precedence over `image.tag`. Pull policy defaults to `IfNotPresent`. Use [published digests](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md) for deployment. |
| `registryPullSecret` | Opts into a workload pull Secret (default `ghcr-pull`). Application setup reuses a valid Secret or prompts for separate GHCR read credentials; provisioning uses its own platform namespace Secret. |
| `configMaps` and `applicationConfig` | Existing releases may use named maps or the conventional app ConfigMap. Use string data and reference Secrets separately. `mediaBucketKey` inserts the effective bucket name. |
| `platform.namespace`, `postgres`, `silo` and `tooling` | Operator settings for provisioners. Match endpoints, administrator Secret references and [images](images.md) to the platform. The namespace is a string, default `platform`. |
| `config.uses: [bootstrap]` or legacy `platformBootstrap.enabled` | Copies the [verified administrator UID](platform-chart.md#administrator-identity) into an immutable local `platform-bootstrap` ConfigMap. Requires a connected Helm installation. |

## Provision data services

Enable each service independently under `infrastructure`. Both are off by default. The chart derives `name`, `namespace`, `credentialsSecretName` and `provisionerServiceAccountName` by default. Preserve existing identities with explicit overrides. These four names must be lowercase DNS labels of at most 30 characters, including derived names. The namespace must match the Helm release namespace.

| Service | Required inputs beyond `enabled: true` | Restricted Secret keys |
| --- | --- | --- |
| `database` | `username` of up to 32 letters, digits or underscores. The database name defaults to the app name with hyphens replaced by underscores. | `POSTGRES_USERNAME` and `POSTGRES_PASSWORD` |
| `media` | A positive `quota` such as `10GB`. The bucket defaults to `<app>-media` and the policy to the bucket name. | `SILO_ACCESS_KEY` and `SILO_SECRET_KEY` |

For example, the release `example-app` provisions `example_app` and uses it in `POSTGRES_URL`. If set, `nameOverride` supplies the app name. Set `infrastructure.database.name` explicitly when preserving a different existing database or when `useNameConventions` is disabled. Database names follow the same character and length limits as usernames. Changing the name does not migrate data.

Request `database` or `media` in each consuming component's `config.uses`. The chart uses that list for both the Service ingress policy and the consumer's environment. If no component requests a given service, declare its clients using one nonempty `clientComponents` or `clientPodSelectors` list. Mixing the two approaches for a service fails rendering. Access policies match both the app namespace and selected Pods. Other network policies can broaden access.

The release creates a platform ServiceAccount, app Role and RoleBinding, access policies and a Silo policy ConfigMap when needed. Revision-specific Jobs run alongside workloads. They create or check the restricted Secret, provision the requested services, validate database ownership and login, and apply bucket permissions and quota. The app runs migrations.

During `register` or `deploy`, application setup uses the host Helm registry login to resolve the latest promoted [provisioning images](images.md#publish-changed-images). Grant the login read access to `home-platform/kubectl` for either service and `home-platform/mc` for media. Each lookup runs once before cluster writes. Activation reuses the registered digests. Explicit image tags, digests and custom repositories take precedence over automatic selection.

Use `infrastructure.runProvisionJobs: false` only for a reviewed handoff of existing resources. It skips credential and service Jobs and their image lookups while keeping permissions and policies. Confirm the Secret, database, account, grants, bucket and quota already match.

## Choose routing

Application setup uses the shared gateway. The standalone options below describe chart capabilities. They are outside the managed setup flow.

- **Shared gateway** — `gateway.registration.enabled` installs the app blueprint and admission guards. Keep `gateway.routesEnabled` false while verifying import, access policy and outpost assignment. The release selects a protected slot and retains it across upgrades. Each app uses its own path on the portal host. Activation requires live checks and a separate upgrade. See [gateway requirements](../helm/home-platform/AUTHORIZATION.md).
- **Standalone Tailscale** — `tailscaleIngress` targets one Service. Supply its name and port, the Ingress name, tags, hostname and matching MagicDNS FQDN. For a named entry in `configMaps`, `endpointKey` sets the HTTPS origin or `endpointListKey` appends it to an existing comma-separated list.
- **Traefik routes** — Enable each `routes` entry and its desired hosts. Set the path, Service, port, host and entrypoint. Prefix stripping defaults on and requires `middlewareName`. Put the Ingress and any TLS Secret in the target Service namespace.

For the shared gateway, use the portal's exact HTTPS `.ts.net` origin without a port or path. Declare the [protected paths](#protected-component-paths) relative to the application base path.

Standalone routes do not add Authentik protection. Never create a second path around a protected gateway.

## Install, upgrade and troubleshoot

Before upgrading to the non-root default, select [application image digests](images.md#application-images) that declare a numeric non-root user. Rebuild incompatible images first. The chart leaves the UID to the image by default. Kubernetes can refuse to start a container if it cannot verify a non-root UID. Check workload readiness after the upgrade.

Follow [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md) for the reviewed OCI install and activation commands. For later upgrades, compare the intended release with the installed resources in both namespaces. Keep the same chart version and workload digests across a registration and activation pair. Wait for Jobs and workloads, then check member access, denial and signed media.

- Offline renders cannot verify registration, route activation or administrator lookup. Use a connected administrator context for those stages.
- An existing Secret must include all requested keys, the matching database username and an alphanumeric database password when applicable. Jobs do not repair partial credentials.
- Changing resource names does not migrate data. Uninstall leaves the generated Secret and external accounts and data behind. Verify backups and rehearse transfer before removing resources from an older release.

## Protected component paths

Set `gateway.basePath` once to publish an app under a different address. The default is `/<slug>`. Use a single segment of up to 48 lowercase letters or digits with optional separating hyphens. Keep the release name and slug stable so the Authentik application, groups and signed media prefix keep their identities.

Declare at least one route for registration. List only the workloads you intend to expose. All Services stay internal (`ClusterIP`). Activation adds a Traefik ingress allowance for each routed component on its target port.

| Field | Meaning |
| --- | --- |
| `component` | Existing key in `components`. The Service port may differ from the container port. |
| `type` | `ui` starts interactive sign-in. `api` returns a JSON error on denial. Browser access requires a shared session and users-group membership. See [Android access](#android-access) for bearer requests. |
| `path` | Unique prefix relative to the base. Defaults to `/` for a single route. Required with multiple routes. |
| `targetPath` | Component prefix after authentication. Defaults to `path`. |

Use `/` or slash-separated segments of ASCII letters, digits, `_` and `-` for both paths. Omit trailing slashes except for `/`. The longest matching segment prefix wins. Traefik preserves the remaining request suffix. By default it removes only the base path.

For example, this configuration sends `/catalog` to `/api` and `/catalog/items` to `/api/items`.

```yaml
gateway:
  registration: { enabled: true }
  basePath: /catalog
  routes:
    - { component: api, type: api, targetPath: /api }
```

The portal launches the root route if present, otherwise the first UI route, otherwise the first API route. An API launch starts an outpost session before returning to the public path. A UI root opens with a trailing slash for relative links. Check application redirects, cookie paths and asset URLs when moving a UI.

For signed URLs, the issuing component requests both `media` and `gateway` in `config.uses`. This enables a separate `/signed-media/<app>` route to Silo, even if the signer is internal. Requesting the two groups on separate components leaves that route disabled. Without database or media provisioning the gateway egress policy denies outbound traffic.

**Changing routes.** The new chart accepts a list under `gateway.routes`. Move entries out of the old `paths` map, remove legacy UI, API and media fields, and leave `gateway.routesEnabled` to setup. Follow the [upgrade order](../helm/home-platform/AUTHORIZATION.md#upgrading-the-gateway-reconciler). For any route change, register with routes closed, verify the new portal entry and permissions, then activate. Plan downtime for active routes. Update clients and bookmarks because old paths do not redirect.

## Android access

Upgrade Home Platform through the [default setup](../README.md) first. It installs the mobile listener during gateway setup. The changed reconciler digest requires both chart upgrades and a new closed registration. Follow the [upgrade order](../helm/home-platform/AUTHORIZATION.md#upgrading-the-gateway-reconciler). Both chart paths trigger publication on main.

Keep mobile disabled in production until staging passes. For an isolated staging host, add the following under `gateway` in the application's declaration and use the normal `setup-application.sh` registration and activation stages. The component must have exactly one API route and use gateway configuration. The example uses the same public and internal API paths as the browser.

```yaml
mobile:
  enabled: true
  redirectUri: lab.hehmde.mobile.debug:/oauth2redirect/example
```

With a single API route, production applications can declare just `mobile: { enabled: true }` under `gateway`. The chart derives the component from that route, the client ID from the application slug and the production redirect as `lab.hehmde.mobile:/oauth2redirect/<slug>`. For multiple API routes, set `component` to select a component with exactly one API. The explicit redirect above selects the debug build.

The public client uses `<slug>-mobile`, one exact redirect and the scopes `openid offline_access <slug>.mobile`. For production omit `.debug` in the scheme. It permits only authorization code and refresh token grants. The mobile application's all-mode policy requires users-group membership and an S256 PKCE challenge. Test missing and plain challenges alongside valid S256, consent, MFA, discovery and the default RSA certificate on the target Authentik build.

Reconciliation compares the imported blueprint with live membership and policy bindings, PKCE expression, provider, callback, grants, flows, lifetimes, signing key metadata and scope mappings. Activation checks the listener's platform ownership, code digest, deployment, Service and network policy. These checks cannot prove that Authentik evaluates mapped claims at issuance and refresh or that network policies block direct access in the deployed cluster.

Traefik v3 uses `IngressRoute` on the private web entrypoint. Each route matches the exact public path and its descendants, excluding registered subroutes and the retired mobile prefix. Both branches use the same target Service and path rewrite. An unmatched request under the application base goes to a denial listener.

| Credentials on the registered API | Result |
| --- | --- |
| No Authorization header | Authentik outpost session and the existing application membership check. Browser cookies, Origin and CSRF checks remain in force. |
| Authorization present, mobile disabled or wrong route | Denied before browser authentication. |
| Empty, repeated or malformed Authorization, or Authorization with Cookie or Origin | Denied before either credential can grant access. |
| Valid mobile bearer | One internal ForwardAuth call. The listener checks signed identity and membership locally. Traefik strips raw credentials and forwards approved identity and `X-Platform-Mobile: <slug>-mobile`. |

The selected backend receives `PLATFORM_MOBILE_CLIENT_ID` on activation. It must check this value for mobile-only operations and continue to authorize every resource. The marker identifies the grant client. It cannot identify a physical device. The request body stays out of ForwardAuth.

Verify the [provider and listener](../helm/home-platform/AUTHORIZATION.md#mobile-token-validation) with two applications, role and membership removal, account disablement, grant revocation, registration withdrawal and a real refresh. Check forged identity headers, direct Pod access, browser errors and signed media through the private ingress. Keep production mobile access closed until those checks and device testing pass.

To withdraw access, set `gateway.mobile.enabled: false` and run `scripts/setup-application.sh register --app NAME --allow-route-downtime` with the reviewed release inputs. The closed registration sets the managed scope to `<slug>.disabled` with an empty claim mapping. Authentik retains the OAuth application, provider and grants. Verify that old grants can no longer refresh into usable access and the app disappears from newly issued catalogs. Revoke old grants in Authentik before any later reactivation. Assume account-wide revocation until single-device behavior is verified. Restore browser access through `scripts/setup-application.sh activate --app NAME` only after the closed registration succeeds.

For a local regression, run `python tests/manual/mobile_gateway.py` with Docker, Helm and PyYAML. It exercises the real Traefik Kubernetes CRD provider and Gunicorn using simulated Kubernetes, JWKS, outpost and backend services. The [provider probe](../tests/manual/mobile_provider_probe.py) requires a disposable Authentik database.

## Deploy a protected application

Use the same script for [routine deployments](#deploy-in-one-invocation) and [staged registration and activation](#register-and-activate) when access must be reviewed before opening routes.

Copy the complete [scripts directory](../scripts/) from a trusted Home Platform revision as described in [onboarding](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/application-onboarding.md#copy-setup-files-to-the-server). The server needs no local chart files. Run [application setup](../scripts/setup-application.sh) on the server from inside the copied directory.

```bash
cd ~/home-platform-setup/scripts
```

The [managed gateway](runbooks/tailscale-access.md#managed-setup) and reconciler must be ready. Use Helm, kubectl, Python 3 and an administrator kubeconfig. Select the cluster with `--kubeconfig FILE` or `KUBECONFIG`. The default is `/etc/rancher/k3s/k3s.yaml`. Run only one deployment at a time across the shared gateway.

### Choose the chart

Setup pulls `oci://ghcr.io/hehmde-lab/home-platform/charts/application` with the invoking user's Helm credentials. On a server prepared with `sudo`, running both scripts as root lets them reuse the same GHCR login. If the pull fails, interactive setup offers one login retry with a GitHub username and classic token with `read:packages` and access to the private chart. For unattended runs, authenticate Helm first. Keep the registry configuration private. Kubernetes image pull Secrets and GitHub CLI credentials are separate.

By default, `register` and `deploy` select the latest published chart. Use `--chart-version` to pin a reviewed version from the current publication workflow. The [publication workflow](https://github.com/hehmde-lab/agent-team/blob/main/docs/organization/ci-cd.md#charts-and-credentials) assigns the chart version and records its source commit in `appVersion`. Setup checks the package metadata and chart defaults for managed gateway and component route support. It refuses downgrades and uses one downloaded archive for the values check and all upgrades in that run.

### Choose release inputs

Use `--app NAME` for the release and namespace, or enter the name when prompted. For `register` and `deploy`, choose how to supply image digests and application values.

- **Local files.** Setup looks for `../../NAME/platform-values.yaml` relative to the scripts directory. Use `--values FILE` for another location and `--overrides FILE` for reviewed settings such as image digests. Repeat overrides on each deploy or registration because setup resets release inputs. Command-line inputs take precedence over `APP_NAME`, `APP_VALUES_FILE` and `APP_OVERRIDES_FILE`.
- **Published images.** By default, `--latest-release OWNER/REPOSITORY` selects the current commit on `main` for both image digests and `platform-values.yaml`. Every component must be published by the application's `publish-images.yml` workflow. To review scans before installation, publish separately first. A successful publication can include HIGH or CRITICAL findings.

Only `--latest-release` needs GitHub CLI (`gh`). [Server initialization](runbooks/debian-bootstrap.md#2-install-the-platform) installs it. If it is missing on an existing managed server, run `sudo bash ./init-server.sh` from the updated `scripts/` directory before retrying.

Setup checks GitHub access before pulling the chart. With `sudo`, setup runs as root. If no environment token is supplied, setup tries a saved token for this repository and then the setup account's GitHub CLI credentials. If the lookup fails, check the repository name and network access. At the hidden prompt, paste a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new) limited to the application repository. Set **Contents** to **Read-only**. For **Actions**, **Read-only** lets setup reuse or watch a publication. **Read and write** also lets it start one. Press Enter with no token to cancel.

After a successful retry, answer `y` to save the token for future runs as the same account. Press Enter to use it once. Saving leaves GitHub CLI account settings unchanged. Helm and image pulls still use separate GHCR credentials.

Save only on a trusted host. Setup stores the token in plaintext at `~/.home-platform/github/owner+repository.token` (lowercase). It requires both subdirectories to be private (`0700`) and the file to be owned by the setup account with mode `0600`. It refuses links or unsafe permissions. To forget a token saved with `sudo` for `owner/example-app`, remove `/root/.home-platform/github/owner+example-app.token`. Revoke an exposed token on GitHub.

For unattended setup, use a saved token, an authenticated account or supply [`GH_TOKEN` or `GITHUB_TOKEN`](https://cli.github.com/manual/gh_help_environment) securely in the setup process's environment. Environment tokens take precedence and are never saved. If an environment token fails or access fails without a terminal, setup stops without prompting.

Register with routes closed.

```bash
sudo bash ./setup-application.sh register --app example-app --latest-release owner/example-app
```

Setup reuses a successful publication for the selected commit. If there is none or its `release-manifest` is missing or expired, setup waits for a matching run already underway or starts `publish-images.yml` on `main`. It waits up to one hour for success and checks the run ID, attempt, source commit, component set, image repositories and digests before installation.

If publication fails, times out or builds a different commit because `main` moved, setup stops. Inspect the run before retrying. A timeout leaves the workflow running. If dispatch is denied, publish on `main` separately and retry.

**Configuration-only changes.** With an explicit `--values-ref` or `--values` option, setup can reuse the latest successful publication on `main` even if it is older. If its manifest is unavailable or no publication exists, setup looks for an active run or starts one at the current commit on `main`. Use `--values-ref` to read `platform-values.yaml` from a branch, tag or commit in the same repository. For example, after converting `gateway.routes` to a list on `main`, register with routes closed.

```bash
sudo bash ./setup-application.sh register --app example-app \
  --latest-release owner/example-app --values-ref main
```

Setup resolves a name such as `release/next` or `v1.2.3` once per invocation, downloads the file at that commit and prints the commit ID. Use [GitHub's explicit forms](https://docs.github.com/en/rest/commits/commits#get-a-commit) such as `heads/release/next` or `tags/v1.2.3` for ambiguous names. To reuse the same values even if the branch or tag moves, pass the full 40-character lowercase commit ID.

Alternatively, use `--values ./platform-values.yaml` in place of `--values-ref main` to read a local file. With `--latest-release`, unset `APP_VALUES_FILE` and `APP_OVERRIDES_FILE` and omit `--overrides`.

Check that the images support the configuration. The component names must match the manifest exactly. Setup applies the published image repositories and digests last. Repeat the values option on subsequent updates until a publication includes the configuration. Activation reuses the registered revision without new inputs.

With either source, `registryPullSecret.enabled` tells setup to reuse a valid application Secret or prompt for separate GHCR read credentials. The platform pull Secret stays in its own namespace.

### Check the protected paths

The script reads the host from `platform/platform-authentik-portal` and pins `gateway.origin` to that HTTPS origin for both stages. Application releases create no additional Tailscale endpoints. The slug is the release name unless `nameOverride` is set. Keep it unique and immutable. Paths belonging to the portal and other platform services are reserved.

| Request for the example release | Access |
| --- | --- |
| `/example-app/` | Shared sign-in and `example-app-users` membership |
| `/example-app/api/` | Same checks, then backend authorization |
| `/example-app/api/reports/` | Same checks, then the reports service on port 90 |
| `/signed-media/example-app/` | Short-lived Silo signature after the app checks access |

Serve assets under the app prefix and use app-specific cookie paths. Request `gateway` on components that need the portal origin and sign-out URL. This example extends the [sample](examples/application-values.yaml) with three routed components and an internal worker, keeping the existing infrastructure block.

```yaml
components:
  api:
    probes: spring
    config:
      uses: [database, media, gateway]
      env: { LOG_LEVEL: info }
  web:
    probes: web
  reports:
    service: { port: 90, targetPort: 9090 }
  worker: {}

gateway:
  registration: { enabled: true }
  routes:
    - { path: /, component: web, type: ui }
    - { path: /api, component: api, type: api }
    - { path: /api/reports, component: reports, type: api }
```

Keep registration enabled so the chart closes ingress during registration. Application setup supplies the origin and controls reconciliation and route activation. For an offline render only, pass `--set gateway.registration.enabled=false --set-string gateway.origin=https://portal.example.ts.net` and omit bootstrap from the test input. Inspect the [standard environment names](../helm/application/README.md#component-configuration). Change the application and declaration together when migrating from legacy ConfigMap key mappings. The [migration procedure](../helm/home-platform/AUTHORIZATION.md#migrate-from-per-application-providers) applies to existing per-app providers.

### Register and activate

Adding or removing a CronJob's `allowManualRun` changes the application's admission policies. Repeat registration with routes closed, verify the installed guards and activate. For an active release schedule downtime and add `--allow-route-downtime` to registration. Check the [Atlas manual run requirements](platform-chart.md#manual-runs) before enabling this option.

For a first deployment, register with routes closed using the published release command above or local files as shown below. Inspect the shared provider, outpost assignment and app-specific users-group binding.

```bash
sudo bash ./setup-application.sh register --app example-app \
  --chart-version "${CHART_VERSION:?select a reviewed chart version}" \
  --values /path/to/platform-values.yaml --overrides /path/to/reviewed-values.yaml
```

Separate activation pulls the installed chart version and checks its source commit against the deployed release. Setup stops if the release revision changes during the download. Inspect the new revision and its access checks before retrying. Activation reuses the registered values and image digests and verifies evidence for the preceding Helm revision. Check membership, MFA, recovery and nonmember denial separately.

```bash
sudo bash ./setup-application.sh activate --app example-app
```

If the registered chart is unavailable, its metadata differs or the registration used the old local chart (`0.1.0`), activation stops. Restore access to the original published package or repeat closed registration with a reviewed published chart and verify again. For active routes, plan downtime before repeating registration.

### Deploy in one invocation

The default `deploy` mode runs registration and activation in sequence when routes are closed. A failed first stage stops deployment. With active routes, a routine deploy keeps them open and checks the previous evidence in one upgrade.

```bash
sudo bash ./setup-application.sh --app example-app
```

For the migration from the single-slot verifier, a changed blueprint or reviewed recovery from a failed release, schedule downtime. Inspect failed hooks and any retained [outpost lock](../helm/home-platform/AUTHORIZATION.md#outpost-lock) first. A failed post-upgrade hook can leave routes active. Repeat registration with the reviewed inputs and `--allow-route-downtime`, then recheck and activate. Confirm one app cannot use another app's group membership, check signed media and test direct service denial after each change.
