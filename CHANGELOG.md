# Changelog

Releases from earlier major versions are archived in [docs/changelog/](https://github.com/atlanhq/application-sdk/tree/main/docs/changelog), one file per major.

## v3.69.0 (January 01, 2027)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.68.1...v3.69.0

### Features

- run the whole contract generate step from the SDK [FND-6590] (#5844) (by @vaibhavatlan in [00e2f95](https://github.com/atlanhq/application-sdk/commit/00e2f95))
- ship CloudStore in the api distribution's cloudstore extra [CONNECT-5059] (#5855) (by @fyzanshaik-atlan in [4b67946](https://github.com/atlanhq/application-sdk/commit/4b67946))

### Bug Fixes

- keep full values in OTEL_RESOURCE_ATTRIBUTES (#5842) (by @KDholakiya in [2011e37](https://github.com/atlanhq/application-sdk/commit/2011e37))
- stop reading a refused or failed request as a missing object (#5854) (by @fyzanshaik-atlan in [7e4a1d1](https://github.com/atlanhq/application-sdk/commit/7e4a1d1))

### Chores

- update dependency pyatlan to >=11.13.0,<12 (#5847) (by @renovate[bot] in [87672a5](https://github.com/atlanhq/application-sdk/commit/87672a5))
- lock file maintenance (#5848) (by @renovate[bot] in [b3e418f](https://github.com/atlanhq/application-sdk/commit/b3e418f))
- clear 2 vulnerabilities (anyio, httpx2) (#5849) (by @connectivity-ai[bot] in [1e712b3](https://github.com/atlanhq/application-sdk/commit/1e712b3))
- bound error-flush coalescing by batches, not uploads [FND-6555] (#5852) (by @cmgrote in [95625bf](https://github.com/atlanhq/application-sdk/commit/95625bf))
- give the GCS large round trip its own 300s timeout [FND-6556] (#5853) (by @cmgrote in [c53c23d](https://github.com/atlanhq/application-sdk/commit/c53c23d))
- update dependency fastapi to >=0.169.1,<0.170.0 (#5856) (by @renovate[bot] in [d997d17](https://github.com/atlanhq/application-sdk/commit/d997d17))
- update dependency pyarrow to v27 (#5822) (by @renovate[bot] in [9df234d](https://github.com/atlanhq/application-sdk/commit/9df234d))
- update softprops/action-gh-release action to v3.1.1 (#5863) (by @renovate[bot] in [30c9d9b](https://github.com/atlanhq/application-sdk/commit/30c9d9b))

### Other Changes

- revert(clients): leave Oracle error codes to the connector (#5843) (by @vaibhavatlan in [b31e4e8](https://github.com/atlanhq/application-sdk/commit/b31e4e8))


## v3.68.1 (December 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.68.0...v3.68.1

### Bug Fixes

- report a full local volume as disk-full when loading previous state (CONAT-11061) (#5800) (by @mothership-ai[bot] in [23e891a](https://github.com/atlanhq/application-sdk/commit/23e891a))
- warn on plaintext Temporal auth and plain-HTTP storage bindings (#5815) (by @Lalit3716-atlan in [c40b564](https://github.com/atlanhq/application-sdk/commit/c40b564))
- report a full local volume as disk-full when writing current state (CONAT-11061) (#5820) (by @vaibhavatlan in [7a22470](https://github.com/atlanhq/application-sdk/commit/7a22470))
- mask the whole braced password in redact_secrets (#5793) (by @fyzanshaik-atlan in [49d7163](https://github.com/atlanhq/application-sdk/commit/49d7163))
- stop losing data on delete and copy, and handle keys consistently (#5794) (by @fyzanshaik-atlan in [3a8096a](https://github.com/atlanhq/application-sdk/commit/3a8096a))
- correct the registry's latest version, deprecate and contract error (#5795) (by @fyzanshaik-atlan in [88aae0a](https://github.com/atlanhq/application-sdk/commit/88aae0a))
- handle big negative integers and name the asset on a missing sql field (#5796) (by @fyzanshaik-atlan in [6d18120](https://github.com/atlanhq/application-sdk/commit/6d18120))
- classify Oracle connect timeouts as an unreachable source (CONAT-11145) [mitigation] (#5829) (by @mothership-ai[bot] in [542312e](https://github.com/atlanhq/application-sdk/commit/542312e))
- grade Avro files in store-assert RECORDS checks (#5832) (by @chaitanyaatlan in [0e49fa9](https://github.com/atlanhq/application-sdk/commit/0e49fa9))

### Chores

- update marocchino/sticky-pull-request-comment action to v4.0.2 (#5808) (by @renovate[bot] in [0ea2ea9](https://github.com/atlanhq/application-sdk/commit/0ea2ea9))
- update postgres:19.0 docker digest to a3b4811 (#5812) (by @renovate[bot] in [41ad760](https://github.com/atlanhq/application-sdk/commit/41ad760))
- update dependency astral-sh/uv to v0.13.16 (#5814) (by @renovate[bot] in [4082f94](https://github.com/atlanhq/application-sdk/commit/4082f94))
- update dependency astral-sh/uv to v0.13.17 (#5817) (by @renovate[bot] in [91a58af](https://github.com/atlanhq/application-sdk/commit/91a58af))
- clear 3 vulnerabilities (fastmcp-slim) (#5818) (by @connectivity-ai[bot] in [8e5ee2c](https://github.com/atlanhq/application-sdk/commit/8e5ee2c))
- stop sending QI and lineage args the apps no longer read, deprecate qi_parsing_mode [FND-6562] (#5821) (by @vaibhavatlan in [430035d](https://github.com/atlanhq/application-sdk/commit/430035d))
- update dependency pyatlan to >=11.12.0,<12 (#5823) (by @renovate[bot] in [79e3045](https://github.com/atlanhq/application-sdk/commit/79e3045))
- clear 6 vulnerabilities (authlib, fastmcp-slim, httpx2) (#5824) (by @connectivity-ai[bot] in [c303f03](https://github.com/atlanhq/application-sdk/commit/c303f03))
- update github-actions (#5825) (by @renovate[bot] in [54267a8](https://github.com/atlanhq/application-sdk/commit/54267a8))
- clear 1 vulnerability (python-dotenv) (#5834) (by @connectivity-ai[bot] in [6350afb](https://github.com/atlanhq/application-sdk/commit/6350afb))


## v3.68.0 (December 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.67.0...v3.68.0

### Features

- log an outcome row for every /auth and /metadata call (#5762) (by @Divyanshu-Patel in [91560c3](https://github.com/atlanhq/application-sdk/commit/91560c3))
- allow store checks under system_apps/ (#5799) (by @mitshah-atlan in [69b3c27](https://github.com/atlanhq/application-sdk/commit/69b3c27))

### Bug Fixes

- count a sealed agent_json spec as populated [FND-6543] (#5766) (by @vaibhavatlan in [9554b4f](https://github.com/atlanhq/application-sdk/commit/9554b4f))
- keep fetch failures recorded before a continue_with hop [FND-6231] (#5764) (by @chetanchoudhary-atlan in [46d9a0e](https://github.com/atlanhq/application-sdk/commit/46d9a0e))

### Refactoring

- remove the deprecated orjson hooks and drop orjson from the SDK [FND-6527] (#5805) (by @vaibhavatlan in [88ef945](https://github.com/atlanhq/application-sdk/commit/88ef945))

### Chores

- update github-actions (#5741) (by @renovate[bot] in [643d705](https://github.com/atlanhq/application-sdk/commit/643d705))
- update google-github-actions/auth digest to 9f73408 (#5743) (by @renovate[bot] in [fe443e5](https://github.com/atlanhq/application-sdk/commit/fe443e5))
- update postgres:19.0 docker digest to d11f64f (#5744) (by @renovate[bot] in [4ec62b1](https://github.com/atlanhq/application-sdk/commit/4ec62b1))
- update postgres:19.0 docker digest to 063f4a7 (#5745) (by @renovate[bot] in [3cd9fa3](https://github.com/atlanhq/application-sdk/commit/3cd9fa3))
- update postgres:19.0 docker digest to f8f9045 (#5746) (by @renovate[bot] in [f0ddac1](https://github.com/atlanhq/application-sdk/commit/f0ddac1))
- update the pinned pkl toolchain to v0.33.2 (#5753) (by @renovate[bot] in [c8d5891](https://github.com/atlanhq/application-sdk/commit/c8d5891))
- update github-actions (#5748) (by @renovate[bot] in [e036c68](https://github.com/atlanhq/application-sdk/commit/e036c68))
- update nginx docker tag to v1.31.11 (#5751) (by @renovate[bot] in [eb28947](https://github.com/atlanhq/application-sdk/commit/eb28947))
- update azure/login digest to dd104cc (#5756) (by @renovate[bot] in [cbff01f](https://github.com/atlanhq/application-sdk/commit/cbff01f))
- clear 4 vulnerabilities (starlette) (#5755) (by @connectivity-ai[bot] in [a082057](https://github.com/atlanhq/application-sdk/commit/a082057))
- update linear/linear-release-action action to v0.18.6 (#5761) (by @renovate[bot] in [7000197](https://github.com/atlanhq/application-sdk/commit/7000197))
- lock file maintenance (#5797) (by @renovate[bot] in [5096cc7](https://github.com/atlanhq/application-sdk/commit/5096cc7))
- update ruff to v0.17.8 (#5752) (by @renovate[bot] in [a8ae610](https://github.com/atlanhq/application-sdk/commit/a8ae610))
- update dependency pandera to >=0.37.1,<0.38.0 (#5754) (by @renovate[bot] in [9f69f0b](https://github.com/atlanhq/application-sdk/commit/9f69f0b))
- update dependency pyatlan to >=11.11.2,<12 (#5803) (by @renovate[bot] in [340d869](https://github.com/atlanhq/application-sdk/commit/340d869))


## v3.67.0 (December 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.66.0...v3.67.0

### Features

- add list_folders, a one-level listing of the folder names under a prefix [SYSAPPS-1314] (#5733) (by @fyzanshaik-atlan in [60636d6](https://github.com/atlanhq/application-sdk/commit/60636d6))
- seal SDR agent_json for the worker that opens it (#5701) (by @Lalit3716-atlan in [abfe62a](https://github.com/atlanhq/application-sdk/commit/abfe62a))
- deprecate the orjson SQL hooks in favour of raw_record_bytes [FND-6483] (#5740) (by @vaibhavatlan in [161124c](https://github.com/atlanhq/application-sdk/commit/161124c))

### Refactoring

- migrate SDK and conformance to msgspec.json [FND-6467] (#5717) (by @vaibhavatlan in [7fe6c24](https://github.com/atlanhq/application-sdk/commit/7fe6c24))

### Documentation

- accept objectstore:// for sensitive files the secret store can't hold (#5732) (by @avinash-ganta in [082f3cb](https://github.com/atlanhq/application-sdk/commit/082f3cb))

### Chores

- update dependency pyatlan to >=11.11.0,<12 (#5716) (by @renovate[bot] in [226f70b](https://github.com/atlanhq/application-sdk/commit/226f70b))
- update dependency pyatlan to >=11.11.1,<12 (#5727) (by @renovate[bot] in [869cb21](https://github.com/atlanhq/application-sdk/commit/869cb21))
- update marocchino/sticky-pull-request-comment action to v4 (#5731) (by @renovate[bot] in [8bc6276](https://github.com/atlanhq/application-sdk/commit/8bc6276))
- update dependency astral-sh/uv to v0.13.14 (#5734) (by @renovate[bot] in [d80f7ff](https://github.com/atlanhq/application-sdk/commit/d80f7ff))
- update pre-commit hook pyyaml to v6.0.5 (#5735) (by @renovate[bot] in [215ce7d](https://github.com/atlanhq/application-sdk/commit/215ce7d))


## v3.66.0 (December 16, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.65.0...v3.66.0

### Features

- RouteE2ETest signs with a scoped OAuth token and checks which build answers [FND-6348] (#5671) (by @hritika-atlan in [75b99cc](https://github.com/atlanhq/application-sdk/commit/75b99cc))

### Bug Fixes

- hold a reference to the background provisioning task so it cannot be garbage-collected [FND-4187] (#5681) (by @cmgrote in [6046f32](https://github.com/atlanhq/application-sdk/commit/6046f32))
- give every zip() an explicit strict= and keep Pkl code lines aligned after a form feed in a string [FND-4184] (#5685) (by @cmgrote in [bc86b61](https://github.com/atlanhq/application-sdk/commit/bc86b61))
- read file content off the event loop in the configmap, UI and config-fallback routes [FND-4185] (#5696) (by @cmgrote in [16803be](https://github.com/atlanhq/application-sdk/commit/16803be))
- publish CVE floors for anyio and urllib3, raise python-multipart to 0.0.31 (#5670) (by @hritika-atlan in [280182d](https://github.com/atlanhq/application-sdk/commit/280182d))

### Chores

- lock file maintenance (#5655) (by @renovate[bot] in [6ddef16](https://github.com/atlanhq/application-sdk/commit/6ddef16))
- remove 1 resolved allowlist entry (#5661) (by @atlan-app-fleet[bot] in [4535e03](https://github.com/atlanhq/application-sdk/commit/4535e03))
- remove 1 resolved allowlist entry (#5659) (by @atlan-app-fleet[bot] in [69c6fc3](https://github.com/atlanhq/application-sdk/commit/69c6fc3))
- lock file maintenance (#5662) (by @renovate[bot] in [b395677](https://github.com/atlanhq/application-sdk/commit/b395677))
- lock file maintenance (#5664) (by @renovate[bot] in [ace5ab0](https://github.com/atlanhq/application-sdk/commit/ace5ab0))
- lock file maintenance (#5665) (by @renovate[bot] in [5862cbd](https://github.com/atlanhq/application-sdk/commit/5862cbd))
- update ruff to v0.17.7 (#5673) (by @cmgrote in [df07c5e](https://github.com/atlanhq/application-sdk/commit/df07c5e))
- lock file maintenance (#5669) (by @renovate[bot] in [9591149](https://github.com/atlanhq/application-sdk/commit/9591149))
- lock file maintenance (#5676) (by @renovate[bot] in [b6402ef](https://github.com/atlanhq/application-sdk/commit/b6402ef))
- bump opentelemetry to 1.46.1/0.67b1 and fastapi to 0.167, migrating off the deprecated otel _logs modules [FND-6358] (#5674) (by @cmgrote in [318a656](https://github.com/atlanhq/application-sdk/commit/318a656))
- every app name is derived from the marketplace name, superseding ADR-0025 [FND-6316] (#5678) (by @cmgrote in [8cc64b7](https://github.com/atlanhq/application-sdk/commit/8cc64b7))
- let the crash guard accept pytest-xdist 3.9 counting the crash twice [FND-6366] (#5679) (by @cmgrote in [4d8b185](https://github.com/atlanhq/application-sdk/commit/4d8b185))
- lock file maintenance (#5677) (by @renovate[bot] in [ab16067](https://github.com/atlanhq/application-sdk/commit/ab16067))
- enable ruff bugbear (B) rules in application-sdk and the conformance package [FND-4191] (#5688) (by @cmgrote in [f111812](https://github.com/atlanhq/application-sdk/commit/f111812))
- clear the in-scope RUF findings (stale noqa, and/or precedence, raises patterns) [FND-4189] (#5689) (by @cmgrote in [ac61705](https://github.com/atlanhq/application-sdk/commit/ac61705))
- resolve every RUF012 mutable class attribute default [FND-4188] (#5691) (by @cmgrote in [0b45290](https://github.com/atlanhq/application-sdk/commit/0b45290))
- lock file maintenance (#5693) (by @renovate[bot] in [c01c8cb](https://github.com/atlanhq/application-sdk/commit/c01c8cb))
- lock file maintenance (#5695) (by @renovate[bot] in [e754562](https://github.com/atlanhq/application-sdk/commit/e754562))
- clear 1 vulnerability (pyyaml) (#5699) (by @connectivity-ai[bot] in [9b4e480](https://github.com/atlanhq/application-sdk/commit/9b4e480))
- enable ruff ASYNC, with a reasoned noqa on each remaining one-off [FND-4192] (#5697) (by @cmgrote in [4e51d0f](https://github.com/atlanhq/application-sdk/commit/4e51d0f))
- update dependency fastapi to >=0.168.0,<0.169.0 (#5698) (by @renovate[bot] in [d9709ff](https://github.com/atlanhq/application-sdk/commit/d9709ff))
- update github-actions (#5708) (by @cmgrote in [309be92](https://github.com/atlanhq/application-sdk/commit/309be92))
- update postgres:19.0 docker digest to ffa9a69 (#5714) (by @renovate[bot] in [2ffd766](https://github.com/atlanhq/application-sdk/commit/2ffd766))
- lock file maintenance (#5709) (by @renovate[bot] in [f615fdb](https://github.com/atlanhq/application-sdk/commit/f615fdb))
- clear 3 vulnerabilities (urllib3) (#5713) (by @connectivity-ai[bot] in [163e94b](https://github.com/atlanhq/application-sdk/commit/163e94b))


## v3.65.0 (December 13, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.64.0...v3.65.0

### Features

- run the Temporal gate's handler call through one shared preflight runner [FND-4113] (#5529) (by @cmgrote in [8f2dfdb](https://github.com/atlanhq/application-sdk/commit/8f2dfdb))
- serve POST /workflows/v1/start in combined mode only [FND-6203] (#5538) (by @cmgrote in [9d31981](https://github.com/atlanhq/application-sdk/commit/9d31981))
- surface plugins for the runner, with one storage rule, one credential source per surface and per-call app identity [FND-4116] (#5540) (by @cmgrote in [df6392d](https://github.com/atlanhq/application-sdk/commit/df6392d))
- run HTTP /check and SDR test-connection on the shared preflight runner [FND-4114] (#5564) (by @cmgrote in [dd33708](https://github.com/atlanhq/application-sdk/commit/dd33708))
- add AEClient.scan_workflow_slugs and deprecate list_workflow_slugs, which no longer returns a cut-off listing as complete [FND-6187] (#5575) (by @cmgrote in [665907a](https://github.com/atlanhq/application-sdk/commit/665907a))
- give run_in_thread a caller deadline so F011 has an SDK-native fix [FND-4109] (#5583) (by @cmgrote in [6c080be](https://github.com/atlanhq/application-sdk/commit/6c080be))
- run the standard preflight scenarios against an app's handler on the gate and the hosted app [FND-4105] (#5584) (by @cmgrote in [ba5bffd](https://github.com/atlanhq/application-sdk/commit/ba5bffd))
- make the blocking-pool width configurable and warn when it is below the per-app cap [FND-6222] (#5595) (by @cmgrote in [137df78](https://github.com/atlanhq/application-sdk/commit/137df78))
- record fetch-failure scope and mark incomplete files [FND-6231] (#5598) (by @chetanchoudhary-atlan in [006457a](https://github.com/atlanhq/application-sdk/commit/006457a))

### Bug Fixes

- refuse a download of the store root instead of pulling the whole bucket [FND-6122] (#5531) (by @cmgrote in [953d48c](https://github.com/atlanhq/application-sdk/commit/953d48c))
- answer a failing MCP tool with its error code, never its raw exception text [FND-6188] (#5532) (by @cmgrote in [caca78d](https://github.com/atlanhq/application-sdk/commit/caca78d))
- redact and cap a failure escaping run() or a @task before it reaches workflow history [FND-6125] (#5536) (by @cmgrote in [f097889](https://github.com/atlanhq/application-sdk/commit/f097889))
- treat an empty upload storage_path as unset and refuse the store root [FND-6123] (#5539) (by @cmgrote in [5f5ab28](https://github.com/atlanhq/application-sdk/commit/5f5ab28))
- serve the dev-only local-vault route only on an explicit opt-in [FND-6129] (#5535) (by @cmgrote in [576743e](https://github.com/atlanhq/application-sdk/commit/576743e))
- redact every AppError evidence value where the wire envelope is built [FND-6127] (#5534) (by @cmgrote in [75175f1](https://github.com/atlanhq/application-sdk/commit/75175f1))
- strip a flat v2 body's lifted credential keys on /start, not only credentials [FND-6128] (#5533) (by @cmgrote in [5182bdf](https://github.com/atlanhq/application-sdk/commit/5182bdf))
- fail the SDR activities with the typed, redacted ApplicationError a @task raises [FND-6126] (#5542) (by @cmgrote in [cd96bab](https://github.com/atlanhq/application-sdk/commit/cd96bab))
- keep ssh_key and other key-bearing fields out of Input._log_summary [FND-6130] (#5541) (by @cmgrote in [cfb192d](https://github.com/atlanhq/application-sdk/commit/cfb192d))
- refuse a store-root ref in run cleanup instead of deleting the whole deployment store [FND-6120] (#5543) (by @cmgrote in [25d78ad](https://github.com/atlanhq/application-sdk/commit/25d78ad))
- read FileReference.storage_path the way upload and download do in persist and materialize [FND-6124] (#5548) (by @cmgrote in [80fa13f](https://github.com/atlanhq/application-sdk/commit/80fa13f))
- refuse a delete_prefix of the store root instead of wiping the whole bucket [FND-6121] (#5558) (by @cmgrote in [fc95696](https://github.com/atlanhq/application-sdk/commit/fc95696))
- redact every SDK secret name in e2e evidence [FND-6164] (#5560) (by @cmgrote in [57c6dcb](https://github.com/atlanhq/application-sdk/commit/57c6dcb))
- fail strict asset validation when no assets were found [FND-6163] (#5559) (by @cmgrote in [eddd3fd](https://github.com/atlanhq/application-sdk/commit/eddd3fd))
- make assert_matches_golden compare null vs absent and bool/int/float strictly [FND-6160] (#5565) (by @cmgrote in [2938938](https://github.com/atlanhq/application-sdk/commit/2938938))
- read an AE run listing without a data list as unanswered [FND-6186] (#5562) (by @cmgrote in [251aeb6](https://github.com/atlanhq/application-sdk/commit/251aeb6))
- reject empty required_dag_nodes and fail the DAG gate on an unwatched run [FND-6185] (#5563) (by @cmgrote in [8b3a8a9](https://github.com/atlanhq/application-sdk/commit/8b3a8a9))
- make MockStateStore answer like DaprStateStore [FND-6162] (#5561) (by @cmgrote in [532dfc1](https://github.com/atlanhq/application-sdk/commit/532dfc1))
- make the harness Exactly matcher compare bool/int/float strictly inside lists and structs [FND-6161] (#5576) (by @cmgrote in [3cc160f](https://github.com/atlanhq/application-sdk/commit/3cc160f))
- persist, materialise and demote FileReferences in sets, dataclasses and model extras [FND-6194] (#5577) (by @cmgrote in [0775f0a](https://github.com/atlanhq/application-sdk/commit/0775f0a))
- report a non-JSON secret-path bundle as a config gap, not a store outage [FND-6135] (#5579) (by @cmgrote in [ce6aaea](https://github.com/atlanhq/application-sdk/commit/ce6aaea))
- refuse a misrouted run in the preflight gate and SqlApp instead of sending it to the vault GUID [FND-6133] (#5581) (by @cmgrote in [7f08154](https://github.com/atlanhq/application-sdk/commit/7f08154))
- report an Azure DNS failure, connection reset or timeout as retryable source-unavailable, not an auth error [FND-6193] (#5585) (by @cmgrote in [b6f7584](https://github.com/atlanhq/application-sdk/commit/b6f7584))
- honour Lazy on list, dict and nested-model FileReference fields [FND-6195] (#5587) (by @cmgrote in [348d7d4](https://github.com/atlanhq/application-sdk/commit/348d7d4))
- answer a bad config body 422 and a store failure 503 the same on worker and host [FND-6131] (#5586) (by @cmgrote in [3a8bda5](https://github.com/atlanhq/application-sdk/commit/3a8bda5))
- drop an event that can never start a workflow instead of asking Dapr to retry it [FND-6134] (#5580) (by @cmgrote in [953c5a2](https://github.com/atlanhq/application-sdk/commit/953c5a2))
- classify a secret-store access denial as PERMISSION and the SDR storage preflight as PRECONDITION [FND-6136] (#5582) (by @cmgrote in [5618a80](https://github.com/atlanhq/application-sdk/commit/5618a80))
- refuse two result refs pinned to one storage_path with different files [FND-6196] (#5589) (by @cmgrote in [8186f93](https://github.com/atlanhq/application-sdk/commit/8186f93))
- keep the secret classifier's retryability and audience through the credential vault and resolver [FND-6192] (#5594) (by @cmgrote in [dfb58b1](https://github.com/atlanhq/application-sdk/commit/dfb58b1))
- answer a raise on /auth and /metadata with the typed failure envelope /check uses [FND-6132] (#5603) (by @cmgrote in [3648a0f](https://github.com/atlanhq/application-sdk/commit/3648a0f))
- resolve /configmap/{id} under ?entrypoint= first and never serve the manifest through it [FND-6137] (#5606) (by @cmgrote in [9e1eac2](https://github.com/atlanhq/application-sdk/commit/9e1eac2))
- delete a closed run's tracked files by the run's pinned cleanup flag, not the releasing pod's env [FND-6141] (#5609) (by @cmgrote in [ffdc3e8](https://github.com/atlanhq/application-sdk/commit/ffdc3e8))
- keep skipped-record and fetch-failure files and the result decode check when the output interceptor setting is off [FND-6140] (#5612) (by @cmgrote in [2a813c5](https://github.com/atlanhq/application-sdk/commit/2a813c5))
- reject @task timing values that cannot work at decoration [FND-6138] (#5611) (by @cmgrote in [54672c5](https://github.com/atlanhq/application-sdk/commit/54672c5))
- warn that --service-name and ATLAN_SERVICE_NAME never reached telemetry, and label --log-level as Uvicorn's [FND-6142] (#5608) (by @cmgrote in [1cd2fd5](https://github.com/atlanhq/application-sdk/commit/1cd2fd5))
- read Dapr component files the way the sidecar does, so a .yml, multi-document or malformed sibling file no longer breaks the object-store lookup [FND-6202] (#5610) (by @cmgrote in [edd009c](https://github.com/atlanhq/application-sdk/commit/edd009c))
- bind an app and task context for each MCP tool call [FND-6190] (#5614) (by @cmgrote in [37c2d3b](https://github.com/atlanhq/application-sdk/commit/37c2d3b))
- read ATLAN_LOG_LEVEL=WARN as WARNING and fall back to INFO on an unknown level instead of crashing the import [FND-6143] (#5615) (by @cmgrote in [0c1152d](https://github.com/atlanhq/application-sdk/commit/0c1152d))
- raise when run()'s annotations do not resolve instead of dropping it and letting the alphabetically first @entrypoint become the default [FND-6139] (#5620) (by @cmgrote in [13ec83c](https://github.com/atlanhq/application-sdk/commit/13ec83c))
- keep a bounded sample of asset-model failures, so a drift that fails every record no longer holds and pickles each failure twice [FND-6146] (#5617) (by @cmgrote in [23b6a2a](https://github.com/atlanhq/application-sdk/commit/23b6a2a))
- deprecate @mcp_tool's positional extras and check its keywords at decoration, so a stray argument no longer stops the handler at startup [FND-6191] (#5623) (by @cmgrote in [b3945b5](https://github.com/atlanhq/application-sdk/commit/b3945b5))
- rerun an isolated call once when another caller's cancel or timeout discards its pool, so one activity's cancel no longer turns every concurrent validation scan into "validator broken" [FND-6144] (#5622) (by @cmgrote in [46b04f2](https://github.com/atlanhq/application-sdk/commit/46b04f2))
- treat GCS "object doesn't exist" as a missing credential config, not a sidecar outage [FND-6232] (#5631) (by @vaibhavatlan in [4e8467b](https://github.com/atlanhq/application-sdk/commit/4e8467b))
- bound each MCP tool call by its task's timeout, so a hung tool no longer holds the handler forever [FND-6189] (#5627) (by @cmgrote in [452a08d](https://github.com/atlanhq/application-sdk/commit/452a08d))
- coalesce logger.error() flushes from async code into one requested flush, so an error burst no longer starts one upload per line [FND-6145] (#5637) (by @cmgrote in [fa7ca66](https://github.com/atlanhq/application-sdk/commit/fa7ca66))
- cap a skipped-record or fetch-failure detail at 2 KB, so one detail=str(exc) holding an error body no longer inflates every kept line [FND-6247] (#5639) (by @cmgrote in [d0402a1](https://github.com/atlanhq/application-sdk/commit/d0402a1))
- raise BrokenProcessPool, not OSError('handle is closed'), when a peer's native crash breaks the pool during a submit [FND-6248] (#5649) (by @cmgrote in [f07ab30](https://github.com/atlanhq/application-sdk/commit/f07ab30))
- attribute each log record to the code that logged it, not to logging's callHandlers or the adapter's level method [FND-6152] (#5642) (by @cmgrote in [692d04c](https://github.com/atlanhq/application-sdk/commit/692d04c))
- record the working-set peak beside the usage peak, so an activity that writes large local files no longer looks like an OOM risk [FND-6200] (#5646) (by @cmgrote in [607500c](https://github.com/atlanhq/application-sdk/commit/607500c))
- run the Pushgateway stale-group sweep in the background, so a degraded gateway no longer delays the worker's first poll [FND-6201] (#5644) (by @cmgrote in [abafda6](https://github.com/atlanhq/application-sdk/commit/abafda6))
- build the event binding when its component YAML is on disk, so a failed or early Dapr metadata read no longer turns lifecycle events off for the life of the pod [FND-6197] (#5645) (by @cmgrote in [63834a5](https://github.com/atlanhq/application-sdk/commit/63834a5))
- route self.logger in a @task through the SDK logger so its records carry the workflow id, activity type, attempt and entry-point app_name [FND-6151] (#5650) (by @cmgrote in [e6764d6](https://github.com/atlanhq/application-sdk/commit/e6764d6))
- count a lifecycle event in Segment only after it is published, so retries and failed publishes no longer inflate workflow and activity counts [FND-6153] (#5651) (by @cmgrote in [bd2e4f2](https://github.com/atlanhq/application-sdk/commit/bd2e4f2))
- record a capped input walk as truncated, and cap the walk per activity rather than per reference [FND-6198] (#5652) (by @cmgrote in [2e34f2f](https://github.com/atlanhq/application-sdk/commit/2e34f2f))
- read the cgroup v2 memory.peak through the descriptor that reset it, so sizing keeps the watermark after a pod's first activity [FND-6199] (#5656) (by @cmgrote in [fbc9bb3](https://github.com/atlanhq/application-sdk/commit/fbc9bb3))
- stamp the run's app_name over a caller's, so blocked runs show their reason on the run page [FND-6315] (#5657) (by @vaibhavatlan in [b1d5543](https://github.com/atlanhq/application-sdk/commit/b1d5543))

### Refactoring

- deprecate POST /workflows/v1/start for removal in v4.0.0 [FND-6204] (#5537) (by @cmgrote in [25486a3](https://github.com/atlanhq/application-sdk/commit/25486a3))
- one OutcomeRow schema for every preflight surface [FND-4115] (#5551) (by @cmgrote in [1205599](https://github.com/atlanhq/application-sdk/commit/1205599))
- build the failure envelope once, so the degraded and reconstruction paths cannot drift from to_failure_details on evidence [FND-6178] (#5626) (by @cmgrote in [f8caade](https://github.com/atlanhq/application-sdk/commit/f8caade))

### Chores

- lock file maintenance (#5472) (by @renovate[bot] in [7c17f9f](https://github.com/atlanhq/application-sdk/commit/7c17f9f))
- describe App.pkl as the only contract base after toolkit 1.0.0 [FND-5570] (#5477) (by @vaibhavatlan in [cba4d28](https://github.com/atlanhq/application-sdk/commit/cba4d28))
- lock file maintenance (#5508) (by @renovate[bot] in [cfbc4b0](https://github.com/atlanhq/application-sdk/commit/cfbc4b0))
- pin gate_action() as a literal table and drop the policy-restating gate tests [FND-4103] (#5488) (by @cmgrote in [ccf529a](https://github.com/atlanhq/application-sdk/commit/ccf529a))
- wait for the requested flush, not an empty buffer, before counting uploads [FND-6055] (#5497) (by @cmgrote in [8bfcc35](https://github.com/atlanhq/application-sdk/commit/8bfcc35))
- check the DNS cut-off by the stalled lookup, not elapsed time [FND-6054] (#5496) (by @cmgrote in [3f84b72](https://github.com/atlanhq/application-sdk/commit/3f84b72))
- lock file maintenance (#5528) (by @renovate[bot] in [c804e25](https://github.com/atlanhq/application-sdk/commit/c804e25))
- lock file maintenance (#5544) (by @renovate[bot] in [f3deb60](https://github.com/atlanhq/application-sdk/commit/f3deb60))
- resolve run_codemods connector type per file from each class's v2 base [FND-6167] (#5546) (by @cmgrote in [65cb5fa](https://github.com/atlanhq/application-sdk/commit/65cb5fa))
- pin C003 required .gitignore entries independently of the check [FND-6179] (#5553) (by @cmgrote in [29e5898](https://github.com/atlanhq/application-sdk/commit/29e5898))
- pin every P021 exact-match I/O call and P023's time.sleep [FND-6181] (#5557) (by @cmgrote in [d1602d1](https://github.com/atlanhq/application-sdk/commit/d1602d1))
- pin P024 against sync AtlanClient from pyatlan_v9 [FND-6180] (#5556) (by @cmgrote in [b2a4c5f](https://github.com/atlanhq/application-sdk/commit/b2a4c5f))
- cover second spellings in K029, T014 and T018 readers [FND-6183] (#5554) (by @cmgrote in [477b2ac](https://github.com/atlanhq/application-sdk/commit/477b2ac))
- pin L010 on credential attribute arguments [FND-6182] (#5555) (by @cmgrote in [9637994](https://github.com/atlanhq/application-sdk/commit/9637994))
- classify v2 Application subclasses as apps and report every connector type in extract_context [FND-6168] (#5552) (by @cmgrote in [7a0cb20](https://github.com/atlanhq/application-sdk/commit/7a0cb20))
- raise temporalio floor to 1.38.0 [FND-6215] (#5571) (by @vaibhavatlan in [218e7e8](https://github.com/atlanhq/application-sdk/commit/218e7e8))
- drop unread connector-type tables and build fingerprint v2 patterns from the mapping table [FND-6169] (#5566) (by @cmgrote in [81c7f77](https://github.com/atlanhq/application-sdk/commit/81c7f77))
- lock file maintenance (#5547) (by @renovate[bot] in [f2569ff](https://github.com/atlanhq/application-sdk/commit/f2569ff))
- lock file maintenance (#5599) (by @renovate[bot] in [eca378b](https://github.com/atlanhq/application-sdk/commit/eca378b))
- lock file maintenance (#5601) (by @renovate[bot] in [9f8d87b](https://github.com/atlanhq/application-sdk/commit/9f8d87b))
- lock file maintenance (#5613) (by @renovate[bot] in [2d21475](https://github.com/atlanhq/application-sdk/commit/2d21475))
- lock file maintenance (#5616) (by @renovate[bot] in [0a13719](https://github.com/atlanhq/application-sdk/commit/0a13719))
- stop the capability manifest offering deprecated methods and properties as module imports [FND-6170] (#5643) (by @cmgrote in [6c15e38](https://github.com/atlanhq/application-sdk/commit/6c15e38))
- lock file maintenance (#5621) (by @renovate[bot] in [d4beef2](https://github.com/atlanhq/application-sdk/commit/d4beef2))
- say which contracts are frozen, since Input and Output are mutable and the framework assigns to Input after construction [FND-6172] (#5641) (by @cmgrote in [b0a04f4](https://github.com/atlanhq/application-sdk/commit/b0a04f4))
- list only rules a hook enforces under "Key Rules Enforced by Pre-commit", name each one's hook or ruff code, and test that each one exists [FND-6173] (#5640) (by @cmgrote in [5804124](https://github.com/atlanhq/application-sdk/commit/5804124))


## v3.64.0 (December 09, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.63.1...v3.64.0

### Features

- publish the gate policy as data and generate the doc tables from it [FND-4100] (#5458) (by @cmgrote in [6b47d87](https://github.com/atlanhq/application-sdk/commit/6b47d87))
- catch a hard gate that can never block on a NOT_READY's category [FND-4121] (#5465) (by @cmgrote in [c53675a](https://github.com/atlanhq/application-sdk/commit/c53675a))
- decide a started run in one pure gate_action() [FND-4101] (#5471) (by @cmgrote in [a6a8db5](https://github.com/atlanhq/application-sdk/commit/a6a8db5))
- declare every preflight setting in one App.preflight_posture [FND-4123] (#5473) (by @cmgrote in [be7dead](https://github.com/atlanhq/application-sdk/commit/be7dead))
- record the gate's decision on every outcome row [FND-4104] (#5474) (by @cmgrote in [ecf58cc](https://github.com/atlanhq/application-sdk/commit/ecf58cc))

### Bug Fixes

- give network paths the UNC form in convert_to_extended_path (#5435) (by @dharmareddy06 in [aa6e300](https://github.com/atlanhq/application-sdk/commit/aa6e300))
- bound a failure's traceback bytes so its typed details survive the server's size limit (#5468) (by @connectivity-ai[bot] in [ab1dd93](https://github.com/atlanhq/application-sdk/commit/ab1dd93))

### Refactoring

- deprecate the _preflight_outcome re-exports in preflight_gate [FND-4122] (#5455) (by @cmgrote in [75e85ba](https://github.com/atlanhq/application-sdk/commit/75e85ba))
- remove the four unused 3.40.0 gate aliases and F015's env-var half [FND-4111] (#5470) (by @cmgrote in [a99fcd1](https://github.com/atlanhq/application-sdk/commit/a99fcd1))
- route the gate activity and workflow frame through one gate_action() call [FND-4102] (#5475) (by @cmgrote in [1345815](https://github.com/atlanhq/application-sdk/commit/1345815))

### Chores

- lock file maintenance (#5431) (by @renovate[bot] in [7608e0b](https://github.com/atlanhq/application-sdk/commit/7608e0b))
- update softprops/action-gh-release action to v3.0.5 (#5437) (by @renovate[bot] in [bad0f2f](https://github.com/atlanhq/application-sdk/commit/bad0f2f))
- lock file maintenance (#5434) (by @renovate[bot] in [5bf1fde](https://github.com/atlanhq/application-sdk/commit/5bf1fde))
- clear 4 vulnerabilities (httpx2) (#5436) (by @connectivity-ai[bot] in [fc6b8f5](https://github.com/atlanhq/application-sdk/commit/fc6b8f5))
- lock file maintenance (#5439) (by @renovate[bot] in [cbc418e](https://github.com/atlanhq/application-sdk/commit/cbc418e))
- lock file maintenance (#5448) (by @renovate[bot] in [75ae6a5](https://github.com/atlanhq/application-sdk/commit/75ae6a5))
- lock file maintenance (#5449) (by @renovate[bot] in [94964ab](https://github.com/atlanhq/application-sdk/commit/94964ab))
- lock file maintenance (#5450) (by @renovate[bot] in [5986f5d](https://github.com/atlanhq/application-sdk/commit/5986f5d))
- describe legacy contract bases as removed in toolkit 1.0.0 [FND-5548] (#5210) (by @vaibhavatlan in [2588110](https://github.com/atlanhq/application-sdk/commit/2588110))
- lock file maintenance (#5453) (by @renovate[bot] in [9370567](https://github.com/atlanhq/application-sdk/commit/9370567))
- lock file maintenance (#5466) (by @renovate[bot] in [6987dc2](https://github.com/atlanhq/application-sdk/commit/6987dc2))

### Other Changes

- test(preflight): pin F015's symbol list and the gate's restated categories to the SDK [FND-4099] (#5467) (by @cmgrote in [44fe477](https://github.com/atlanhq/application-sdk/commit/44fe477))


## v3.63.1 (December 05, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.63.0...v3.63.1

### Bug Fixes

- measure /live fatal-recovery and idle windows on the monotonic clock [FND-5719] (#5394) (by @cmgrote in [d34fcc0](https://github.com/atlanhq/application-sdk/commit/d34fcc0))
- cancel the handler's probe when the gate is cancelled [FND-5716] (#5397) (by @cmgrote in [ae205d9](https://github.com/atlanhq/application-sdk/commit/ae205d9))
- track the flush error() starts in async code so flush_all waits for it [FND-5715] (#5395) (by @cmgrote in [2c8320b](https://github.com/atlanhq/application-sdk/commit/2c8320b))
- jitter the not-found re-read ladder and widen P060 to value retries [FND-5718] (#5399) (by @cmgrote in [a31acf5](https://github.com/atlanhq/application-sdk/commit/a31acf5))
- kill a cancelled run_fault_isolated caller's child and remove its spill dir [FND-5717] (#5400) (by @cmgrote in [28e5333](https://github.com/atlanhq/application-sdk/commit/28e5333))
- stop expand_dotted_keys from mutating its input (#5414) (by @dharmareddy06 in [063da65](https://github.com/atlanhq/application-sdk/commit/063da65))
- make the TEMPORARY_PATH test redirect reach SqlApp by reading the staging root at call time [FND-5723] (#5428) (by @cmgrote in [84fb861](https://github.com/atlanhq/application-sdk/commit/84fb861))
- refuse a task result over Temporal's payload limit before persisting its FileReferences [FND-5737] (#5425) (by @cmgrote in [0e833b4](https://github.com/atlanhq/application-sdk/commit/0e833b4))

### Refactoring

- share one duplicate-name scan between @task and @entrypoint collection [FND-5738] (#5421) (by @cmgrote in [c57ac56](https://github.com/atlanhq/application-sdk/commit/c57ac56))

### Chores

- sync daprd pin to 1.19.3 (#5392) (by @atlan-app-fleet[bot] in [14a4217](https://github.com/atlanhq/application-sdk/commit/14a4217))
- cap opentelemetry-api below 1.46 so FastAPI telemetry stops 500ing every request [FND-5913] (#5402) (by @cmgrote in [015276d](https://github.com/atlanhq/application-sdk/commit/015276d))
- lock file maintenance (#5391) (by @renovate[bot] in [3c6d294](https://github.com/atlanhq/application-sdk/commit/3c6d294))
- skip a synced .venv in every migration walker [FND-5729] (#5409) (by @cmgrote in [9ecd832](https://github.com/atlanhq/application-sdk/commit/9ecd832))
- lock file maintenance (#5405) (by @renovate[bot] in [20d49da](https://github.com/atlanhq/application-sdk/commit/20d49da))
- rename the uses of a renamed v2 symbol, and fail check_migration on one left unbound [FND-5733] (#5411) (by @cmgrote in [3a3d48b](https://github.com/atlanhq/application-sdk/commit/3a3d48b))
- flag import of a removed SDK module in the rewriter, and fail check_migration on one in an unparseable file [FND-5730] (#5413) (by @cmgrote in [7eb6cb0](https://github.com/atlanhq/application-sdk/commit/7eb6cb0))
- rewrite activities.common.utils onto the public application_sdk.execution, and fail when a mapping target is SDK-private [FND-5735] (#5415) (by @cmgrote in [536d655](https://github.com/atlanhq/application-sdk/commit/536d655))
- lock file maintenance (#5412) (by @renovate[bot] in [9a190af](https://github.com/atlanhq/application-sdk/commit/9a190af))
- make rewrite_imports a no-op on its own output, and fail the run on a file it cannot read or parse [FND-5736] (#5416) (by @cmgrote in [9cb94ec](https://github.com/atlanhq/application-sdk/commit/9cb94ec))
- split an import whose symbols map to several v3 modules into one import per module, never dropping a name [FND-5732] (#5418) (by @cmgrote in [1a9c1f3](https://github.com/atlanhq/application-sdk/commit/1a9c1f3))
- lock file maintenance (#5417) (by @renovate[bot] in [2170696](https://github.com/atlanhq/application-sdk/commit/2170696))
- make run_worker fail the run on a sandbox refusal, as the shipped kit does [FND-5725] (#5426) (by @cmgrote in [7f13e08](https://github.com/atlanhq/application-sdk/commit/7f13e08))
- put the real-GCS large-payload keys under a per-run prefix, and guard binding tests against fixed keys [FND-5726] (#5423) (by @cmgrote in [1ce117e](https://github.com/atlanhq/application-sdk/commit/1ce117e))
- lock file maintenance (#5422) (by @renovate[bot] in [78c6ada](https://github.com/atlanhq/application-sdk/commit/78c6ada))
- stop the commit hook from committing unstaged hunks after a pre-commit fix [FND-5711] (#5427) (by @cmgrote in [47d7409](https://github.com/atlanhq/application-sdk/commit/47d7409))
- poll the cookbook integration tests' Temporal queries with a deadline, drop the sleeps before updates and signals, and fail on new ones [FND-5724] (#5424) (by @cmgrote in [28db303](https://github.com/atlanhq/application-sdk/commit/28db303))
- stop the integration temporal_client binding the fixed Prometheus port [FND-5727] (#5432) (by @cmgrote in [c326924](https://github.com/atlanhq/application-sdk/commit/c326924))
- document why the shipped set has no secretstore and pin every other component to the generated set [FND-5714] (#5419) (by @cmgrote in [cd87507](https://github.com/atlanhq/application-sdk/commit/cd87507))


## v3.63.0 (December 04, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.62.0...v3.63.0

### Features

- warn when a storage call passes a second endpoint or store positionally [FND-5632] (#5341) (by @cmgrote in [2cb2c3f](https://github.com/atlanhq/application-sdk/commit/2cb2c3f))
- find other published workflows of an app on a connection (#5359) (by @connectivity-ai[bot] in [8cada59](https://github.com/atlanhq/application-sdk/commit/8cada59))
- refuse a second published workflow of an app on one connection (#5360) (by @connectivity-ai[bot] in [026199f](https://github.com/atlanhq/application-sdk/commit/026199f))
- add public get_bytes and get_json small-object readers [FND-5633] (#5370) (by @cmgrote in [d7f1f17](https://github.com/atlanhq/application-sdk/commit/d7f1f17))
- one ObjectMeta record for every storage metadata result [FND-5634] (#5375) (by @cmgrote in [0f1e317](https://github.com/atlanhq/application-sdk/commit/0f1e317))
- FND-5375 EventStartedE2ETest for runs an event starts (#5362) (by @hritika-atlan in [fa9e321](https://github.com/atlanhq/application-sdk/commit/fa9e321))

### Bug Fixes

- stop the console writer at exit so a late record can't abort the interpreter [FND-5722] (#5350) (by @cmgrote in [5be1071](https://github.com/atlanhq/application-sdk/commit/5be1071))
- honour the transfer-concurrency and chunk settings in every public storage function [FND-5635] (#5366) (by @cmgrote in [357625c](https://github.com/atlanhq/application-sdk/commit/357625c))
- read only published workflow versions in the AE walk [FND-5858] (#5368) (by @cmgrote in [73018ea](https://github.com/atlanhq/application-sdk/commit/73018ea))
- classify Oracle no-listener connect errors as source unavailable (CONAT-9750) [mitigation] (#5381) (by @mothership-ai[bot] in [ac31e80](https://github.com/atlanhq/application-sdk/commit/ac31e80))
- BaseClient follows a redirect only on the same host without an HTTPS downgrade and never turns a POST into a body-less GET [FND-5631] (#5379) (by @cmgrote in [442027b](https://github.com/atlanhq/application-sdk/commit/442027b))
- skip the setup-route check for a sole contract with no card (#5383) (by @fardinkhan-atlan in [ace5be3](https://github.com/atlanhq/application-sdk/commit/ace5be3))
- strip only the .sql extension in read_sql_files (#5382) (by @dharmareddy06 in [30eda90](https://github.com/atlanhq/application-sdk/commit/30eda90))
- raise on duplicate query keys and match .sql in any case in read_sql_files (#5386) (by @cmgrote in [5c2ead3](https://github.com/atlanhq/application-sdk/commit/5c2ead3))

### Refactoring

- name credentials in ClientInterface.load and deprecate its catch-alls [FND-5637] (#5374) (by @cmgrote in [35b0ee2](https://github.com/atlanhq/application-sdk/commit/35b0ee2))

### Chores

- update nginx docker tag to v1.31.10 (#5344) (by @renovate[bot] in [9064407](https://github.com/atlanhq/application-sdk/commit/9064407))
- remove 2 resolved allowlist entries (#5348) (by @atlan-app-fleet[bot] in [84fa650](https://github.com/atlanhq/application-sdk/commit/84fa650))
- lock file maintenance (#5343) (by @renovate[bot] in [fc146bd](https://github.com/atlanhq/application-sdk/commit/fc146bd))
- turn the nightly mutation smoke green and catch split-test drift on PRs [FND-5720] (#5354) (by @cmgrote in [9bafe05](https://github.com/atlanhq/application-sdk/commit/9bafe05))
- lock file maintenance (#5357) (by @renovate[bot] in [d419eb4](https://github.com/atlanhq/application-sdk/commit/d419eb4))
- delete the unrun e2e-tenant-install workflow and sdk_consumer_staleness_audit script [FND-5742] (#5352) (by @cmgrote in [48d4dae](https://github.com/atlanhq/application-sdk/commit/48d4dae))
- lock file maintenance (#5363) (by @renovate[bot] in [7f577f2](https://github.com/atlanhq/application-sdk/commit/7f577f2))
- clear 4 vulnerabilities (authlib) (#5371) (by @connectivity-ai[bot] in [7004a9d](https://github.com/atlanhq/application-sdk/commit/7004a9d))
- lock file maintenance (#5367) (by @renovate[bot] in [09ff6ca](https://github.com/atlanhq/application-sdk/commit/09ff6ca))
- split test_catalog.py and run the module-size guard on every PR [FND-5877] (#5376) (by @cmgrote in [25e04e3](https://github.com/atlanhq/application-sdk/commit/25e04e3))
- lock file maintenance (#5373) (by @renovate[bot] in [0198c83](https://github.com/atlanhq/application-sdk/commit/0198c83))
- lock file maintenance (#5377) (by @renovate[bot] in [14ebe46](https://github.com/atlanhq/application-sdk/commit/14ebe46))
- fail the script-test session when a test leaves a process running, and fix the one that did [FND-5881] (#5380) (by @cmgrote in [053d3c3](https://github.com/atlanhq/application-sdk/commit/053d3c3))
- end the run when an xdist worker crashes instead of hanging to the job timeout [FND-5898] (#5388) (by @cmgrote in [0d48337](https://github.com/atlanhq/application-sdk/commit/0d48337))
- lock file maintenance (#5384) (by @renovate[bot] in [3f6aa93](https://github.com/atlanhq/application-sdk/commit/3f6aa93))
- cap httpx and pyatlan only at the next major so the lock resolves [FND-5901] (#5389) (by @cmgrote in [593b3d5](https://github.com/atlanhq/application-sdk/commit/593b3d5))
- lock file maintenance (#5390) (by @renovate[bot] in [da8abeb](https://github.com/atlanhq/application-sdk/commit/da8abeb))


## v3.62.0 (December 02, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.61.0...v3.62.0

### Features

- take the flush_otlp_logs and flush_console_logs bounds in seconds as timeout_seconds [FND-5639] (#5342) (by @cmgrote in [9454f21](https://github.com/atlanhq/application-sdk/commit/9454f21))

### Bug Fixes

- an SDR secret-store access denial is the customer's config failure, not a retryable outage (#5279) (by @connectivity-ai[bot] in [03b46f4](https://github.com/atlanhq/application-sdk/commit/03b46f4))
- run the result decode check before FileReferences are uploaded [FND-5629] (#5285) (by @cmgrote in [f2056ca](https://github.com/atlanhq/application-sdk/commit/f2056ca))
- write a float NaN or Infinity in raw JSONL as text, not null [FND-5627] (#5284) (by @cmgrote in [2ba8e17](https://github.com/atlanhq/application-sdk/commit/2ba8e17))
- refuse a sync @entrypoint and a duplicate entry-point name at class definition [FND-5626] (#5282) (by @cmgrote in [a1c6b92](https://github.com/atlanhq/application-sdk/commit/a1c6b92))
- one dot-segment rule for every caller-supplied path field [FND-5630] (#5290) (by @cmgrote in [e64a276](https://github.com/atlanhq/application-sdk/commit/e64a276))
- keep NaN and Infinity in nested models across Temporal [FND-5628] (#5283) (by @cmgrote in [b60173a](https://github.com/atlanhq/application-sdk/commit/b60173a))
- keep argo-artifacts/ current-state out of cleanup_storage [FND-5625] (#5294) (by @cmgrote in [81407a9](https://github.com/atlanhq/application-sdk/commit/81407a9))
- download an uploaded file into a run-owned private dir that retries resume in and cleanup removes [FND-5624] (#5295) (by @cmgrote in [9a6262d](https://github.com/atlanhq/application-sdk/commit/9a6262d))
- run the app's preflight gate and one workflow attempt in the integration kit [FND-5677] (#5287) (by @cmgrote in [d8bd74e](https://github.com/atlanhq/application-sdk/commit/d8bd74e))
- keep at most 25 sample failures in an artifact validation report and count the rest by kind [FND-5657] (#5312) (by @cmgrote in [669b217](https://github.com/atlanhq/application-sdk/commit/669b217))
- restore the DAPR_* env vars and remove the generated components dir when daprd fails to spawn [FND-5663] (#5314) (by @cmgrote in [d406cdb](https://github.com/atlanhq/application-sdk/commit/d406cdb))
- hand logger.error() flushes from worker threads to the observability loop, coalesced, instead of a blocking upload per call [FND-5656] (#5313) (by @cmgrote in [8267318](https://github.com/atlanhq/application-sdk/commit/8267318))
- read the credential_files base from TEMPORARY_PATH at call time so the test redirect moves it [FND-5654] (#5321) (by @cmgrote in [c5036e6](https://github.com/atlanhq/application-sdk/commit/c5036e6))
- stop counting the console format's display strings as dropped log fields [FND-5658] (#5326) (by @cmgrote in [65290aa](https://github.com/atlanhq/application-sdk/commit/65290aa))
- read ATLAN_MAX_NO_PROGRESS_SECONDS through one parser, so the watchdog and the storage lock-wait cap agree on 1200.0, 0 and negative values [FND-5642] (#5327) (by @cmgrote in [cc5682c](https://github.com/atlanhq/application-sdk/commit/cc5682c))
- keep config, stores and the Temporal client per handler service, so a second service no longer rewires the first [FND-5652] (#5322) (by @cmgrote in [e97821d](https://github.com/atlanhq/application-sdk/commit/e97821d))
- mask a secret name the same way in log lines, the failure envelope and input summaries [FND-5641] (#5331) (by @cmgrote in [15b261d](https://github.com/atlanhq/application-sdk/commit/15b261d))
- name the raised AppError leaf in Raises sections that still promised a builtin [FND-5636] (#5340) (by @cmgrote in [6255973](https://github.com/atlanhq/application-sdk/commit/6255973))
- FND-5759 resolve an unmatched configmap id through the requested entrypoint (#5336) (by @sachi-atlan in [1c06f0a](https://github.com/atlanhq/application-sdk/commit/1c06f0a))

### Performance

- raise the log and metrics batch size defaults to 2000 so the flush interval decides at normal volume [FND-5660] (#5311) (by @cmgrote in [830be06](https://github.com/atlanhq/application-sdk/commit/830be06))
- skip the redaction passes that cannot match, so a secret-free traceback is redacted in about 4% of the time [FND-5659] (#5323) (by @cmgrote in [ee2279f](https://github.com/atlanhq/application-sdk/commit/ee2279f))

### Refactoring

- import the storage task helpers at module scope and patch them where _app_tasks uses them [FND-5655] (#5332) (by @cmgrote in [c5857b6](https://github.com/atlanhq/application-sdk/commit/c5857b6))

### Chores

- lock file maintenance (#5274) (by @renovate[bot] in [45d4c0d](https://github.com/atlanhq/application-sdk/commit/45d4c0d))
- update linear/linear-release-action action to v0.18.3 (#5292) (by @renovate[bot] in [969e891](https://github.com/atlanhq/application-sdk/commit/969e891))
- update sigstore/cosign-installer action to v4.1.4 (#5297) (by @renovate[bot] in [862d302](https://github.com/atlanhq/application-sdk/commit/862d302))
- update dependency astral-sh/uv to v0.13.10 (#5300) (by @renovate[bot] in [e174e59](https://github.com/atlanhq/application-sdk/commit/e174e59))
- make audit-consumers reuse peer clones next to application-sdk, falling back to /tmp clones [FND-5702] (#5303) (by @cmgrote in [0aa4101](https://github.com/atlanhq/application-sdk/commit/0aa4101))
- hold every test root to the 1,500-line and wall-clock guards, and split the two reviewer test modules by area [FND-5651] (#5302) (by @cmgrote in [ade41bc](https://github.com/atlanhq/application-sdk/commit/ade41bc))
- kill the four correlation-ID propagation mutations in the log interceptor [FND-5672] (#5310) (by @cmgrote in [3d5049f](https://github.com/atlanhq/application-sdk/commit/3d5049f))
- fail when the direct event-ingress client drops TLS verification or the lock retry interval is hard-coded [FND-5673] (#5309) (by @cmgrote in [9534f38](https://github.com/atlanhq/application-sdk/commit/9534f38))
- pin SqlApp's connection qualified name and source tag prefix [FND-5674] (#5307) (by @cmgrote in [eecc0b6](https://github.com/atlanhq/application-sdk/commit/eecc0b6))
- pin the request-body cap at its edge so a doubled limit or a dropped Content-Length check fails [FND-5670] (#5306) (by @cmgrote in [e09ac48](https://github.com/atlanhq/application-sdk/commit/e09ac48))
- run_codemods collects files when the app sits under a dot-directory [FND-5662] (#5315) (by @cmgrote in [3d3ec23](https://github.com/atlanhq/application-sdk/commit/3d3ec23))
- pin vault-outage propagation, agent typed section, Dapr client close and secret-store lookups as must-kill mutations [FND-5671] (#5308) (by @cmgrote in [90f363d](https://github.com/atlanhq/application-sdk/commit/90f363d))
- warm the isolation child before the killed-scan timeout and release the cancelled scan on a file, not a 3 s sleep [FND-5665] (#5316) (by @cmgrote in [dca28bc](https://github.com/atlanhq/application-sdk/commit/dca28bc))
- delete fixtures and support helpers nothing uses, and fail on new ones [FND-5667] (#5317) (by @cmgrote in [357d6c6](https://github.com/atlanhq/application-sdk/commit/357d6c6))
- preload pyatlan.client.aio so a Pytester test that runs first cannot purge the open_lineage models [FND-5669] (#5324) (by @cmgrote in [149b911](https://github.com/atlanhq/application-sdk/commit/149b911))
- declare category, audience and retryability on multi-parent AppError leaves instead of inheriting them from base order [FND-5653] (#5320) (by @cmgrote in [552aaed](https://github.com/atlanhq/application-sdk/commit/552aaed))
- lock file maintenance (#5293) (by @renovate[bot] in [115506a](https://github.com/atlanhq/application-sdk/commit/115506a))
- keep anchored or tagged quoted YAML values whole when the resync gate strips comments [FND-5644] (#5328) (by @cmgrote in [2d36ad4](https://github.com/atlanhq/application-sdk/commit/2d36ad4))
- allowlist CVE-2026-107494, CVE-2026-124709 (HIGH 30d SLA) (#5337) (by @atlan-app-fleet[bot] in [bbc6e36](https://github.com/atlanhq/application-sdk/commit/bbc6e36))
- stop the sizing sink fixture's periodic flush before a test patches _flush_buffer [FND-5747] (#5339) (by @cmgrote in [2c6e1dc](https://github.com/atlanhq/application-sdk/commit/2c6e1dc))
- check the restart wait against its deadline, not a float difference [FND-5748] (#5338) (by @cmgrote in [572f295](https://github.com/atlanhq/application-sdk/commit/572f295))
- lock file maintenance (#5330) (by @renovate[bot] in [b2a8acf](https://github.com/atlanhq/application-sdk/commit/b2a8acf))


## v3.61.0 (December 01, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.60.0...v3.61.0

### Features

- FND-5374 RouteE2ETest base for apps whose work is an HTTP route (#5068) (by @sachi-atlan in [6b6d426](https://github.com/atlanhq/application-sdk/commit/6b6d426))
- warn at startup about shadowed or ignored per-entry-point hooks, deprecate core.compute_manifest [FND-5235] (#5261) (by @cmgrote in [69b0168](https://github.com/atlanhq/application-sdk/commit/69b0168))

### Bug Fixes

- document every runtime env var and register the dead .env.example names, enforced by a coverage test [FND-4270] (#5153) (by @cmgrote in [cd660b5](https://github.com/atlanhq/application-sdk/commit/cd660b5))
- restore ATLAN_LOCAL_DEVELOPMENT in connector-integration-tests and stop flagging it as removed [FND-5517] (#5164) (by @cmgrote in [e609fd0](https://github.com/atlanhq/application-sdk/commit/e609fd0))
- route CloudStore.get_bytes through the shared read primitive and gather failure classifiers in storage/_classify [FND-4682] (#5167) (by @cmgrote in [153114a](https://github.com/atlanhq/application-sdk/commit/153114a))
- fail worker /live when a deadlock interrupt wedges an import [FND-5531] (#5170) (by @cmgrote in [96189ff](https://github.com/atlanhq/application-sdk/commit/96189ff))
- resolve the connection's defaultCredentialGuid when the input names no credential [FND-2655] (#5157) (by @vaibhavatlan in [ab96867](https://github.com/atlanhq/application-sdk/commit/ab96867))
- fail the integration kit's run on non-deterministic workflow code instead of hanging [FND-5513] (#5162) (by @vaibhavatlan in [9b98136](https://github.com/atlanhq/application-sdk/commit/9b98136))
- raise AppContextError, not temporalio RuntimeError, from app_state outside a task [FND-5513] (#5160) (by @vaibhavatlan in [1c8ea79](https://github.com/atlanhq/application-sdk/commit/1c8ea79))
- give DAPR_COMPONENTS_PATH, ATLAN_DEPLOYMENT_NAME and the pod name one reader and one default each [FND-4265] (#5175) (by @cmgrote in [a9ed95d](https://github.com/atlanhq/application-sdk/commit/a9ed95d))
- classify sql driver errors by their base classes (#5179) (by @connectivity-ai[bot] in [a4f67dd](https://github.com/atlanhq/application-sdk/commit/a4f67dd))
- rename the colliding testing.Handler and template Upload contracts, deprecate ExecutionSettings' unread Temporal fields, mark deprecated names in the capability manifest [FND-4095] (#5180) (by @cmgrote in [41dc11c](https://github.com/atlanhq/application-sdk/commit/41dc11c))
- let the Symbol Removal Check accept deleting a parameter the base release deprecated [FND-5542] (#5181) (by @cmgrote in [6d5064c](https://github.com/atlanhq/application-sdk/commit/6d5064c))
- break the SDK's import cycles and lift 214 in-function imports [FND-4260] (#5177) (by @cmgrote in [8a804e3](https://github.com/atlanhq/application-sdk/commit/8a804e3))
- build OTLP log records through public, non-deprecated OpenTelemetry APIs [FND-5473] (#5191) (by @cmgrote in [d8bb5f1](https://github.com/atlanhq/application-sdk/commit/d8bb5f1))
- kill hung isolation children through kill_workers(), and survive a loguru without _core [FND-5477] (#5193) (by @cmgrote in [40a6492](https://github.com/atlanhq/application-sdk/commit/40a6492))
- cap requires-python below 3.15 and report next-Python install blockers [FND-5476] (#5195) (by @cmgrote in [d20cd39](https://github.com/atlanhq/application-sdk/commit/d20cd39))
- always read through SQLAlchemy text() and raise the sqlalchemy floor to 2.0.42 [FND-5475] (#5192) (by @cmgrote in [15c3653](https://github.com/atlanhq/application-sdk/commit/15c3653))
- raise on duplicate SQL column names and read PEP 249 tuple descriptions [FND-5456] (#5222) (by @cmgrote in [185dd12](https://github.com/atlanhq/application-sdk/commit/185dd12))
- RollingFileWriter no longer flushes after its block raised, and removes a chunk a failed flush_fn left [FND-5461] (#5218) (by @cmgrote in [4bac34f](https://github.com/atlanhq/application-sdk/commit/4bac34f))
- state save, pub/sub publish and put_json refuse a non-JSON value as a non-retryable caller error, not a sidecar outage [FND-5458] (#5223) (by @cmgrote in [a1b442a](https://github.com/atlanhq/application-sdk/commit/a1b442a))
- type a disk-full OSError from task code as DiskFullError at the activity boundary [FND-5460] (#5221) (by @cmgrote in [42713af](https://github.com/atlanhq/application-sdk/commit/42713af))
- keep Decimal digits, write NaN and Infinity as text rather than null, and log non-UTF-8 bytes in raw JSONL [FND-5455] (#5219) (by @cmgrote in [089b4fc](https://github.com/atlanhq/application-sdk/commit/089b4fc))
- keep NaN and Infinity across Temporal, and fail the activity when its result would not decode [FND-5454] (#5220) (by @cmgrote in [72075b1](https://github.com/atlanhq/application-sdk/commit/72075b1))
- check nested models for payload safety, and fail an oversized task result without retrying [FND-5457] (#5224) (by @cmgrote in [8064005](https://github.com/atlanhq/application-sdk/commit/8064005))
- delete what finished FileReferences uploaded when a sibling's persist fails [FND-5450] (#5230) (by @cmgrote in [bd2813e](https://github.com/atlanhq/application-sdk/commit/bd2813e))
- refuse a workflow_id with a '..' segment, and keep a run's scratch dir inside its own app's tree [FND-5449] (#5233) (by @cmgrote in [0f43c0e](https://github.com/atlanhq/application-sdk/commit/0f43c0e))
- make Input.config_hash() equal across processes for set fields [FND-5459] (#5234) (by @cmgrote in [677b122](https://github.com/atlanhq/application-sdk/commit/677b122))
- keep SpillableDict stores under TEMPORARY_PATH and remove them when the scan is killed [FND-5452] (#5232) (by @cmgrote in [090128c](https://github.com/atlanhq/application-sdk/commit/090128c))
- resolve a UI-upload credential file into its private directory under filename [FND-5453] (#5231) (by @cmgrote in [6371a63](https://github.com/atlanhq/application-sdk/commit/6371a63))
- type a missing [sql] extra, driver or dialect as a packaging error [FND-5469] (#5240) (by @cmgrote in [23135e6](https://github.com/atlanhq/application-sdk/commit/23135e6))
- route 4 hand-written DeprecationWarnings through warn_deprecated [FND-5470] (#5241) (by @cmgrote in [ca3041a](https://github.com/atlanhq/application-sdk/commit/ca3041a))
- refuse a duplicate task name or app name at class definition [FND-5466] (#5239) (by @cmgrote in [84ad26f](https://github.com/atlanhq/application-sdk/commit/84ad26f))
- point DaprNotDetectedError and the local-dev docs at run_dev_combined, not poe start-deps [FND-5468] (#5238) (by @cmgrote in [3df48bb](https://github.com/atlanhq/application-sdk/commit/3df48bb))
- refuse a non-async @task at class definition, and stop telling authors to define a dataclass [FND-5467] (#5243) (by @cmgrote in [cd5c717](https://github.com/atlanhq/application-sdk/commit/cd5c717))
- resolve --app before starting infrastructure, log expected startup errors without a traceback [FND-5465] (#5244) (by @cmgrote in [40060f2](https://github.com/atlanhq/application-sdk/commit/40060f2))
- run the exit-time flushes before Python closes its thread pools [FND-5464] (#5246) (by @cmgrote in [4666db5](https://github.com/atlanhq/application-sdk/commit/4666db5))
- refuse an upload prefix under argo-artifacts on the worker [FND-5448] (#5242) (by @cmgrote in [d08eb60](https://github.com/atlanhq/application-sdk/commit/d08eb60))
- fall back across STS endpoints for cross-account S3 assume-role (#5198) (by @suresh-atlan in [938fb66](https://github.com/atlanhq/application-sdk/commit/938fb66))
- remove a closed run's scratch dir on every worker that ran its tasks [FND-5451] (#5247) (by @cmgrote in [626e85d](https://github.com/atlanhq/application-sdk/commit/626e85d))
- give entrypoint an overload pair so a bare @entrypoint method keeps its type [FND-5233] (#5252) (by @cmgrote in [e7b8bf4](https://github.com/atlanhq/application-sdk/commit/e7b8bf4))
- derive ExtractionOutput.success from status so a successful SqlApp run no longer reports success=False [FND-5232] (#5253) (by @cmgrote in [cfe46b0](https://github.com/atlanhq/application-sdk/commit/cfe46b0))
- key rows and wrap driver errors the same in sync and async run_query [FND-5236] (#5254) (by @cmgrote in [31a7957](https://github.com/atlanhq/application-sdk/commit/31a7957))
- make App generic over run's input and output so a narrowed run override type-checks [FND-5463] (#5255) (by @cmgrote in [0743863](https://github.com/atlanhq/application-sdk/commit/0743863))
- refuse a @dataclass Input or Output at @task and @entrypoint, and stop docstrings teaching it [FND-5234] (#5260) (by @cmgrote in [427c024](https://github.com/atlanhq/application-sdk/commit/427c024))
- drop private helpers from app.base __all__ so the capability manifest stops offering them as API [FND-5238] (#5259) (by @cmgrote in [cf96345](https://github.com/atlanhq/application-sdk/commit/cf96345))
- parse token expiry, split OAuth scopes and redact parse errors [FND-5231] (#5257) (by @cmgrote in [48d266c](https://github.com/atlanhq/application-sdk/commit/48d266c))
- wait for obstore's threads to leave the loop before exit, so a short script no longer aborts [FND-5618] (#5263) (by @cmgrote in [af6e007](https://github.com/atlanhq/application-sdk/commit/af6e007))
- deprecate the clients.ssl_utils and storage._obstore_config shims [FND-5239] (#5262) (by @cmgrote in [0d54b9f](https://github.com/atlanhq/application-sdk/commit/0d54b9f))
- a log call's own app_name reaches the sink, and a strict xfail must name its ticket [FND-5241] (#5266) (by @cmgrote in [7790832](https://github.com/atlanhq/application-sdk/commit/7790832))
- delete ImportError fallbacks for core dependencies and guard against new ones [FND-5248] (#5267) (by @cmgrote in [e6ab31f](https://github.com/atlanhq/application-sdk/commit/e6ab31f))

### Refactoring

- ship the storage read and write path in the api wheel's obstore extra, so the API host calls the worker's primitives [FND-5510] (#5171) (by @cmgrote in [8f91523](https://github.com/atlanhq/application-sdk/commit/8f91523))
- declare __all__ on every public module so imported names stop pinning the symbol-removal gate [FND-4259] (#5174) (by @cmgrote in [19243b0](https://github.com/atlanhq/application-sdk/commit/19243b0))
- delete the state_store= parameter and the interceptor build-constant aliases past their removal version [FND-4094] (#5178) (by @cmgrote in [46f6560](https://github.com/atlanhq/application-sdk/commit/46f6560))
- move the workflow and event routes out of service.py into their own route modules [FND-4261] (#5189) (by @cmgrote in [15c9dfe](https://github.com/atlanhq/application-sdk/commit/15c9dfe))
- split storage/ops.py, templates/sql_app.py and testing/e2e/base.py under 1,200 lines [FND-4267] (#5190) (by @cmgrote in [081aa3a](https://github.com/atlanhq/application-sdk/commit/081aa3a))
- move workflow generation and storage task bodies out of app/base.py and break the app/execution import cycle [FND-4263] (#5201) (by @cmgrote in [5b219e2](https://github.com/atlanhq/application-sdk/commit/5b219e2))
- collapse duplicated helpers into one in-workflow check, one workflow-id reader, one signature validator and one reader body [FND-4264] (#5214) (by @cmgrote in [537b228](https://github.com/atlanhq/application-sdk/commit/537b228))
- one bootstrap for worker and combined mode, and combined mode now takes the OOM-restart hold [FND-4097] (#5212) (by @cmgrote in [1cdcfa9](https://github.com/atlanhq/application-sdk/commit/1cdcfa9))
- read App and Input settings by attribute, not getattr string [FND-5237] (#5256) (by @cmgrote in [5b018a4](https://github.com/atlanhq/application-sdk/commit/5b018a4))

### Documentation

- move doc examples off deprecated SDK symbols and fail any that use one [FND-4268] (#5155) (by @cmgrote in [2bfca40](https://github.com/atlanhq/application-sdk/commit/2bfca40))

### Chores

- update postgres:19.0 docker digest to 4ea94de (#5163) (by @renovate[bot] in [999b32e](https://github.com/atlanhq/application-sdk/commit/999b32e))
- record the consolidated API host as ADR-0023, mark ADR-0001 superseded in part, add a Status column to the ADR index [FND-5246] (#5166) (by @cmgrote in [9a657fc](https://github.com/atlanhq/application-sdk/commit/9a657fc))
- update dependency pyatlan to >=11.9.0,<12 (#5176) (by @renovate[bot] in [8ad1022](https://github.com/atlanhq/application-sdk/commit/8ad1022))
- assert the RDS token call arguments and client credentials in the IAM token tests [FND-5479] (#5182) (by @cmgrote in [e8156ee](https://github.com/atlanhq/application-sdk/commit/e8156ee))
- assert the worker and combined Temporal client gets every connection field [FND-5478] (#5183) (by @cmgrote in [84f9462](https://github.com/atlanhq/application-sdk/commit/84f9462))
- pin the redacted cause chain on every translating branch of the activity wrapper [FND-5481] (#5185) (by @cmgrote in [8feb2dd](https://github.com/atlanhq/application-sdk/commit/8feb2dd))
- assert @task heartbeat_timeout reaches the activity dispatch [FND-5480] (#5184) (by @cmgrote in [bf91675](https://github.com/atlanhq/application-sdk/commit/bf91675))
- assert the failure was reached in 26 must-not-raise tests, and guard the shape [FND-5482] (#5186) (by @cmgrote in [e27342b](https://github.com/atlanhq/application-sdk/commit/e27342b))
- update astral-sh/setup-uv action to v10.4.0 (#5188) (by @renovate[bot] in [77aa73f](https://github.com/atlanhq/application-sdk/commit/77aa73f))
- pin the asyncio fixture loop scope and fail SDK-attributed DeprecationWarnings [FND-5474] (#5194) (by @cmgrote in [789de8b](https://github.com/atlanhq/application-sdk/commit/789de8b))
- lock file maintenance (#4718) (by @renovate[bot] in [602a89a](https://github.com/atlanhq/application-sdk/commit/602a89a))
- move the [mcp] extra to fastmcp 4, and bound Renovate range-bump relocks so fast-cadence dependencies pass dep-cooldown [FND-5472] (#5199) (by @cmgrote in [0aed2c7](https://github.com/atlanhq/application-sdk/commit/0aed2c7))
- lock file maintenance (#5200) (by @renovate[bot] in [bb8c6e5](https://github.com/atlanhq/application-sdk/commit/bb8c6e5))
- allowlist CVE-2026-18140 (HIGH 30d SLA) (#5208) (by @atlan-app-fleet[bot] in [157f183](https://github.com/atlanhq/application-sdk/commit/157f183))
- wait on the hung child's sentinel instead of racing the executor's reap [FND-5579] (#5216) (by @cmgrote in [2b0a0fb](https://github.com/atlanhq/application-sdk/commit/2b0a0fb))
- lock file maintenance (#5207) (by @renovate[bot] in [01f4a6a](https://github.com/atlanhq/application-sdk/commit/01f4a6a))
- update softprops/action-gh-release digest to 88b7839 (#5227) (by @renovate[bot] in [e8c1af5](https://github.com/atlanhq/application-sdk/commit/e8c1af5))
- lock file maintenance (#5217) (by @renovate[bot] in [d07e530](https://github.com/atlanhq/application-sdk/commit/d07e530))
- make scaffold-app generate an app that passes pyright and sets DB_CONFIG [FND-5462] (#5245) (by @cmgrote in [2a0492e](https://github.com/atlanhq/application-sdk/commit/2a0492e))
- lock file maintenance (#5248) (by @renovate[bot] in [93520cf](https://github.com/atlanhq/application-sdk/commit/93520cf))
- lock file maintenance (#5251) (by @renovate[bot] in [682d4b3](https://github.com/atlanhq/application-sdk/commit/682d4b3))
- lock file maintenance (#5258) (by @renovate[bot] in [da497df](https://github.com/atlanhq/application-sdk/commit/da497df))
- lock file maintenance (#5264) (by @renovate[bot] in [6c5b1ea](https://github.com/atlanhq/application-sdk/commit/6c5b1ea))
- update github-actions (#5237) (by @renovate[bot] in [acfd7ff](https://github.com/atlanhq/application-sdk/commit/acfd7ff))
- lock file maintenance (#5268) (by @renovate[bot] in [1de6262](https://github.com/atlanhq/application-sdk/commit/1de6262))
- hold pytest below 9.2 so --dist loadgroup keeps procpool tests on one worker [FND-5243] (#5265) (by @cmgrote in [a21b2e8](https://github.com/atlanhq/application-sdk/commit/a21b2e8))
- split the 19 unit-test modules over 1,500 lines and guard the limit [FND-5242] (#5271) (by @cmgrote in [2b862a4](https://github.com/atlanhq/application-sdk/commit/2b862a4))
- lock file maintenance (#5270) (by @renovate[bot] in [893a33b](https://github.com/atlanhq/application-sdk/commit/893a33b))
- give each BaseClient its own default dicts, and enable ruff UP and B006 [FND-5249] (#5273) (by @cmgrote in [7965ebd](https://github.com/atlanhq/application-sdk/commit/7965ebd))


## v3.60.0 (November 26, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.59.0...v3.60.0

### Features

- record per-item fetch failures as a run artifact and PARTIAL_SUCCESS [FND-5294] (#5073) (by @cmgrote in [016f5a5](https://github.com/atlanhq/application-sdk/commit/016f5a5))
- warn at class definition on bad App and SqlApp config ClassVars [FND-5228] (#5092) (by @cmgrote in [bd893bf](https://github.com/atlanhq/application-sdk/commit/bd893bf))
- make extract_entity, transform_entity and resolve_output_path public [FND-4686] (#5129) (by @cmgrote in [430929d](https://github.com/atlanhq/application-sdk/commit/430929d))
- one settings type per cloud for every obstore store builder [FND-4681] (#5131) (by @cmgrote in [db40405](https://github.com/atlanhq/application-sdk/commit/db40405))
- lift connector credential-form fields as credential keys on every surface, deprecate patching service globals, and add B010 for SDK rebinds [FND-4688] (#5132) (by @cmgrote in [da0aba3](https://github.com/atlanhq/application-sdk/commit/da0aba3))
- rebuild a typed AppError from FailureDetails outside SqlApp [FND-4687] (#5135) (by @cmgrote in [524129b](https://github.com/atlanhq/application-sdk/commit/524129b))
- one byte-put primitive, CloudStore delegates to batch [FND-4684] (#5137) (by @cmgrote in [d0c2ee6](https://github.com/atlanhq/application-sdk/commit/d0c2ee6))
- the API host writes the .sha256 sidecar and reads store failures through the worker's table [FND-4683] (#5142) (by @cmgrote in [1dabb09](https://github.com/atlanhq/application-sdk/commit/1dabb09))

### Bug Fixes

- redact object-store credential key names in redact_secrets (#5078) (by @cmgrote in [a3ef470](https://github.com/atlanhq/application-sdk/commit/a3ef470))
- pin run-shaping worker flags on the run so replay follows history [FND-5221] (#5075) (by @cmgrote in [34bc216](https://github.com/atlanhq/application-sdk/commit/34bc216))
- wrap @task methods before first-activation signal/update handlers run [FND-5219] (#5085) (by @cmgrote in [775c97d](https://github.com/atlanhq/application-sdk/commit/775c97d))
- use UTC for partitions and Segment timestamps, monotonic clock for durations [FND-5226] (#5088) (by @cmgrote in [8ddf32e](https://github.com/atlanhq/application-sdk/commit/8ddf32e))
- emit the documented stable HTTP duration metric by default [FND-5227] (#5091) (by @cmgrote in [bca4695](https://github.com/atlanhq/application-sdk/commit/bca4695))
- an empty env value keeps the default at every string read [FND-5223] (#5094) (by @cmgrote in [032ea6b](https://github.com/atlanhq/application-sdk/commit/032ea6b))
- let SqlApp extract/transform tasks take the env timeout defaults [FND-5224] (#5118) (by @cmgrote in [b919356](https://github.com/atlanhq/application-sdk/commit/b919356))
- make the console sink's lock re-entrant so a finalizer cannot deadlock logging (FND-5437) (#5123) (by @vaibhavatlan in [7ab9f6a](https://github.com/atlanhq/application-sdk/commit/7ab9f6a))
- resolve the egress proxy with one rule at every connection [FND-5225] (#5120) (by @cmgrote in [e4e86cf](https://github.com/atlanhq/application-sdk/commit/e4e86cf))
- warn when @task gets retry_policy and a retry scalar together [FND-5229] (#5126) (by @cmgrote in [ddc8a9b](https://github.com/atlanhq/application-sdk/commit/ddc8a9b))
- one canonical type form for every backwards-compat checker [FND-4685] (#5130) (by @cmgrote in [eed35a6](https://github.com/atlanhq/application-sdk/commit/eed35a6))
- grade a slashed qualified name on its ancestors' boundaries (FND-5435) (#5122) (by @vaibhavatlan in [76fedbb](https://github.com/atlanhq/application-sdk/commit/76fedbb))

### Refactoring

- render CI Dapr components from the SDK's own templates [FND-4698] (#5112) (by @cmgrote in [b96eb79](https://github.com/atlanhq/application-sdk/commit/b96eb79))
- move infra bootstrap, restart supervisor, shutdown policy and dev runner out of main.py [FND-4689] (#5133) (by @cmgrote in [50724b0](https://github.com/atlanhq/application-sdk/commit/50724b0))
- one release train for conformance and contract-toolkit, __version__ from package metadata [FND-4672] (#5146) (by @cmgrote in [dc4c5f7](https://github.com/atlanhq/application-sdk/commit/dc4c5f7))

### Chores

- make _gha importable when unit tests load parse_atlan_yaml (#5107) (by @cmgrote in [d8906d9](https://github.com/atlanhq/application-sdk/commit/d8906d9))
- delete inert Vale styles, workflow templates, security dashboard and stale READMEs [FND-4696] (#5109) (by @cmgrote in [fc70172](https://github.com/atlanhq/application-sdk/commit/fc70172))
- hold sibling threads until the failure is raised in TestFirstFailureStopsSiblings [FND-5415] (#5106) (by @cmgrote in [f0936ff](https://github.com/atlanhq/application-sdk/commit/f0936ff))
- raise transfer-budget wait bound to the 30s floor [FND-4843] (#5104) (by @cmgrote in [3afe0d6](https://github.com/atlanhq/application-sdk/commit/3afe0d6))
- parametrise repeated-scaffold test clusters [FND-4943] (#5117) (by @cmgrote in [f0dffd6](https://github.com/atlanhq/application-sdk/commit/f0dffd6))
- share per-file test doubles and fixtures through _doubles.py and conftests [FND-4942] (#5121) (by @cmgrote in [ba17375](https://github.com/atlanhq/application-sdk/commit/ba17375))
- add a shared FakeAE and DAG result builders, migrate 13 doubles and 19 helpers [FND-4941] (#5119) (by @cmgrote in [ae34ad0](https://github.com/atlanhq/application-sdk/commit/ae34ad0))
- update github-actions (#5070) (by @renovate[bot] in [bf0ee1b](https://github.com/atlanhq/application-sdk/commit/bf0ee1b))
- update postgres:19.0 docker digest to aaa10f7 (#5081) (by @renovate[bot] in [787bb21](https://github.com/atlanhq/application-sdk/commit/787bb21))
- drop registry and infrastructure resets the unit conftest already does [FND-4940] (#5127) (by @cmgrote in [1bc49e6](https://github.com/atlanhq/application-sdk/commit/1bc49e6))
- update aws-actions/configure-aws-credentials digest to 4566689 (#5136) (by @renovate[bot] in [60ec97f](https://github.com/atlanhq/application-sdk/commit/60ec97f))


## v3.59.0 (November 24, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.58.1...v3.59.0

### Features

- give apps a workflow-safe per-run scratch dir and flag tempfile in app code [FND-5364] (#5057) (by @cmgrote in [bbfd627](https://github.com/atlanhq/application-sdk/commit/bbfd627))
- stamp workflow_type on the activity ExecutionContext [FND-5390] (#5066) (by @cmgrote in [63e68ab](https://github.com/atlanhq/application-sdk/commit/63e68ab))

### Bug Fixes

- a generated _input.py that fails to import surfaces its error instead of serving the thin contract [FND-4092] (#5008) (by @cmgrote in [8574323](https://github.com/atlanhq/application-sdk/commit/8574323))
- bind daprd's HTTP and gRPC APIs to loopback only [FND-5211] (#5043) (by @cmgrote in [cb488ec](https://github.com/atlanhq/application-sdk/commit/cb488ec))
- encode every SQL connection-URL field, validate host and port [FND-5212] (#5042) (by @cmgrote in [7a07a05](https://github.com/atlanhq/application-sdk/commit/7a07a05))
- cap request bodies on the worker and the host, 413 over the cap [FND-5214] (#5044) (by @cmgrote in [749331a](https://github.com/atlanhq/application-sdk/commit/749331a))
- reject a trailing backslash and run the regex-structure check on the raw-dict path [FND-5216] (#5041) (by @cmgrote in [c538cea](https://github.com/atlanhq/application-sdk/commit/c538cea))
- validate the upload prefix on the worker too, refuse SDK-owned roots [FND-5213] (#5049) (by @cmgrote in [885bd80](https://github.com/atlanhq/application-sdk/commit/885bd80))
- scope /stop, /result and /status to this app's task queue [FND-5215] (#5051) (by @cmgrote in [3487505](https://github.com/atlanhq/application-sdk/commit/3487505))
- record one workflow metric sample per run across evictions and worker changes [FND-5217] (#5054) (by @cmgrote in [8c1a4ee](https://github.com/atlanhq/application-sdk/commit/8c1a4ee))
- run handler mode on one event loop [FND-5222] (#5055) (by @cmgrote in [bfc8bfd](https://github.com/atlanhq/application-sdk/commit/bfc8bfd))
- sandbox-check app and template workflow code [FND-5218] (#5056) (by @cmgrote in [ff22148](https://github.com/atlanhq/application-sdk/commit/ff22148))
- clean other workers' TRANSIENT refs and release per-run app state on every worker [FND-5220] (#5072) (by @cmgrote in [d87828f](https://github.com/atlanhq/application-sdk/commit/d87828f))

### Chores

- sync daprd pin to 1.19.2 (#5018) (by @atlan-app-fleet[bot] in [132531b](https://github.com/atlanhq/application-sdk/commit/132531b))
- update actions/create-github-app-token digest to f418cff (#5025) (by @renovate[bot] in [e944ce3](https://github.com/atlanhq/application-sdk/commit/e944ce3))
- suppress L002 on check_migration's stdlib logger so main's Conformance run goes green (#5026) (by @vaibhavatlan in [471ffde](https://github.com/atlanhq/application-sdk/commit/471ffde))
- update postgres:19.0 docker digest to 766ddae (#5052) (by @renovate[bot] in [db6141f](https://github.com/atlanhq/application-sdk/commit/db6141f))
- update pre-commit hook pyyaml to v6.0.4 (#5059) (by @renovate[bot] in [490e365](https://github.com/atlanhq/application-sdk/commit/490e365))
- update postgres:19.0 docker digest to e99b332 (#5058) (by @renovate[bot] in [1e560b4](https://github.com/atlanhq/application-sdk/commit/1e560b4))
- update postgres:19.0 docker digest to 4ae330e (#5074) (by @renovate[bot] in [6494208](https://github.com/atlanhq/application-sdk/commit/6494208))


## v3.58.1 (November 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.58.0...v3.58.1

### Bug Fixes

- stop fake-source reverse-DNS on bind, and cut kube and loop-stall test wall-clock [FND-5168] (#4968) (by @cmgrote in [b9a2336](https://github.com/atlanhq/application-sdk/commit/b9a2336))
- read preflight outcome rows from the real log sink so gate tests patch no logger [FND-4293] (#4967) (by @cmgrote in [596930c](https://github.com/atlanhq/application-sdk/commit/596930c))
- bound the JSON output strategy, repair the permanently skipped tests, and fail unticketed skips [FND-4286] (#4970) (by @cmgrote in [d9002a1](https://github.com/atlanhq/application-sdk/commit/d9002a1))
- fail closed when the worker health gate cannot be read, and make every broad-except suppression live [FND-4294] (#4976) (by @cmgrote in [d236e7c](https://github.com/atlanhq/application-sdk/commit/d236e7c))
- warn when run_dev_combined gets the ignored credential_stores, deprecate unreferenced public names, and delete dead private code [FND-4922] (#4979) (by @cmgrote in [47796be](https://github.com/atlanhq/application-sdk/commit/47796be))
- share one release-asset downloader between daprd and pkl, so the pkl fetch times out and a wrong pin fails on the first attempt [FND-4923] (#4982) (by @cmgrote in [b54443c](https://github.com/atlanhq/application-sdk/commit/b54443c))
- stop the logger's periodic flush on reset, and keep every sink's flush bookkeeping on the base [FND-4918] (#4983) (by @cmgrote in [53e28dd](https://github.com/atlanhq/application-sdk/commit/53e28dd))
- redact the cause in str() of every legacy-coded error and replace 27 copies of error_code/__str__/__init__ with one mixin [FND-4917] (#4984) (by @cmgrote in [3ca7fb3](https://github.com/atlanhq/application-sdk/commit/3ca7fb3))
- log handled failures at WARNING, rate-limit observability self-failures, and flag ERROR in a recovering except with conformance L022 [FND-4296] (#4990) (by @cmgrote in [96d28f2](https://github.com/atlanhq/application-sdk/commit/96d28f2))
- compose the run prefix in one place, from the App that owns the run [FND-4921] (#4988) (by @cmgrote in [8062b27](https://github.com/atlanhq/application-sdk/commit/8062b27))
- a connect timeout blocks the hard gate whichever path saw it, client credential errors are CredentialErrors with one parse code, and every SDK exception is an AppError [FND-4298] (#4997) (by @cmgrote in [2e94804](https://github.com/atlanhq/application-sdk/commit/2e94804))
- structured log fields the allowlist drops are counted and reported, extra= dicts are spread into fields, and a test holds SDK log calls to the allowlist [FND-4297] (#5000) (by @cmgrote in [8f93521](https://github.com/atlanhq/application-sdk/commit/8f93521))
- a workflow result whose model has aliased fields keeps every field when outputs merge [FND-4089] (#5007) (by @cmgrote in [39d7280](https://github.com/atlanhq/application-sdk/commit/39d7280))
- create_data_converter ignores additional_converters and App.payload_converters with a deprecation warning, instead of crashing [FND-4091] (#5010) (by @cmgrote in [5d47cd1](https://github.com/atlanhq/application-sdk/commit/5d47cd1))

### Performance

- the isolated asset scan returns only the bounded event and report, so a batch that fails on every record no longer re-creates its failures in the worker [FND-4088] (#5009) (by @cmgrote in [3dbd51f](https://github.com/atlanhq/application-sdk/commit/3dbd51f))

### Refactoring

- share the entrypoint, entrypoint_ref and agent_json fields through one request base [FND-4920] (#4981) (by @cmgrote in [7e59322](https://github.com/atlanhq/application-sdk/commit/7e59322))
- route every AtlanLoggerAdapter level method through one _emit, and deprecate activity() and the two unregistered sinks [FND-4919] (#4986) (by @cmgrote in [7822c1f](https://github.com/atlanhq/application-sdk/commit/7822c1f))
- deprecate the dead get_activity_options builder and test the live dispatch path instead [FND-4916] (#4993) (by @cmgrote in [47ba579](https://github.com/atlanhq/application-sdk/commit/47ba579))
- make code the one error vocabulary — AAF-* codes come from one table and warn on use, and conformance E022 flags DEFAULT_ERROR_CODE [FND-4299] (#4996) (by @cmgrote in [e8a369f](https://github.com/atlanhq/application-sdk/commit/e8a369f))
- hold Any in SDK signatures to a shrinking ANN401 baseline and type 90 sites in contracts, app, handler and storage [FND-4301] (#4998) (by @cmgrote in [361c8ab](https://github.com/atlanhq/application-sdk/commit/361c8ab))

### Documentation

- ApplicationError documents the parameters Temporal accepts, not a cause= kwarg it rejects [FND-4093] (#5006) (by @cmgrote in [2143d58](https://github.com/atlanhq/application-sdk/commit/2143d58))

### Chores

- update codex-/return-dispatch action to v4.1.0 (#4931) (by @renovate[bot] in [0948ef8](https://github.com/atlanhq/application-sdk/commit/0948ef8))
- remove 1 resolved allowlist entry (#4940) (by @atlan-app-fleet[bot] in [4b13fde](https://github.com/atlanhq/application-sdk/commit/4b13fde))
- run the load and integration-example trees, delete the never-run SDK e2e checks [FND-4291] (#4951) (by @cmgrote in [319ed12](https://github.com/atlanhq/application-sdk/commit/319ed12))
- update nginx docker tag to v1.31.8 (#4954) (by @renovate[bot] in [ef4f516](https://github.com/atlanhq/application-sdk/commit/ef4f516))
- update postgres docker tag to v16.16 (#4955) (by @renovate[bot] in [4df80c3](https://github.com/atlanhq/application-sdk/commit/4df80c3))
- update temporalio/auto-setup docker tag to v1.29.7 (#4956) (by @renovate[bot] in [b1f6fe9](https://github.com/atlanhq/application-sdk/commit/b1f6fe9))
- update dependency fastapi to >=0.163.0,<0.164.0 (#4952) (by @renovate[bot] in [329e152](https://github.com/atlanhq/application-sdk/commit/329e152))
- update postgres docker tag to v18 (#4957) (by @renovate[bot] in [45c3280](https://github.com/atlanhq/application-sdk/commit/45c3280))
- deprecate orphaned Hypothesis strategies, merge the SQL duplicate, bound every integer [FND-4292] (#4958) (by @cmgrote in [01c2817](https://github.com/atlanhq/application-sdk/commit/01c2817))
- bump authlib to 1.9.9 (#4962) (by @endor-labs-pro[bot] in [aad9276](https://github.com/atlanhq/application-sdk/commit/aad9276))
- stop the decorator duration and transfer-budget load tests flaking [FND-5173, FND-5174] (#4969) (by @cmgrote in [7b9cf75](https://github.com/atlanhq/application-sdk/commit/7b9cf75))
- intercept unmocked Dapr sidecar calls on every OS and run the socket guard on Windows unit legs [FND-4287] (#4972) (by @cmgrote in [807d22c](https://github.com/atlanhq/application-sdk/commit/807d22c))
- run the full unit suite with every dependency group on Python 3.14 [FND-4288] (#4975) (by @cmgrote in [eff623e](https://github.com/atlanhq/application-sdk/commit/eff623e))
- make pyright's bug-catching rules errors under a shrink-only baseline, and replace every type: ignore [FND-4295] (#4978) (by @cmgrote in [d58a4f9](https://github.com/atlanhq/application-sdk/commit/d58a4f9))
- update nginx docker tag to v1.31.9 (#4987) (by @renovate[bot] in [ed12865](https://github.com/atlanhq/application-sdk/commit/ed12865))
- update nginx:1.31.9-alpine docker digest to 90b6bd2 (#4991) (by @renovate[bot] in [b1da254](https://github.com/atlanhq/application-sdk/commit/b1da254))
- update postgres:18.7 docker digest to e754b83 (#4992) (by @renovate[bot] in [8497653](https://github.com/atlanhq/application-sdk/commit/8497653))
- update postgres:18.7 docker digest to eb63372 (#5003) (by @renovate[bot] in [e49b45d](https://github.com/atlanhq/application-sdk/commit/e49b45d))
- update postgres docker tag to v19 (#5004) (by @renovate[bot] in [de84094](https://github.com/atlanhq/application-sdk/commit/de84094))
- update the pinned pkl toolchain to v0.33.1 (#5011) (by @renovate[bot] in [79c1107](https://github.com/atlanhq/application-sdk/commit/79c1107))
- update dependency fastapi to >=0.165.0,<0.166.0 (#5012) (by @renovate[bot] in [3c2e6b0](https://github.com/atlanhq/application-sdk/commit/3c2e6b0))
- update github-actions (#4980) (by @renovate[bot] in [ffd2755](https://github.com/atlanhq/application-sdk/commit/ffd2755))
- update nginx:1.31.9-alpine docker digest to fb46585 (#5002) (by @renovate[bot] in [fdff402](https://github.com/atlanhq/application-sdk/commit/fdff402))


## v3.58.0 (November 17, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.57.0...v3.58.0

### Features

- assert a kit run's output against declared schemas with value rules, replacing validate_with_pandera [FND-5007] (#4905) (by @cmgrote in [5e0338d](https://github.com/atlanhq/application-sdk/commit/5e0338d))

### Bug Fixes

- raise non-deprecated leaves instead of the ten error classes due for v4.0 removal [FND-4910] (#4902) (by @cmgrote in [f461f45](https://github.com/atlanhq/application-sdk/commit/f461f45))
- emit @observability spans with their real duration, and stop uploading trace files nothing reads [FND-4913] (#4904) (by @cmgrote in [6a117d0](https://github.com/atlanhq/application-sdk/commit/6a117d0))
- read the CPU limit in get_actual_cpu_count, and deprecate file_converter, the Redshift helpers, get_safe_num_threads, TaskResult and the v2 event-registration models for v4.0 [FND-4914] (#4906) (by @cmgrote in [e643594](https://github.com/atlanhq/application-sdk/commit/e643594))
- BaseClient default transport honors HTTPS_PROXY/NO_PROXY (#4921) (by @Lalit3716-atlan in [60c2a84](https://github.com/atlanhq/application-sdk/commit/60c2a84))

### Refactoring

- import the AE DAG types from harness.automation_engine, not the deprecated e2e.client, and point the full_dag notices there [FND-4912] (#4900) (by @cmgrote in [b7b01bd](https://github.com/atlanhq/application-sdk/commit/b7b01bd))
- deprecate the 46 names that exist only to serve BaseIntegrationTest, pointing the pandera validators and IntegrationTestClient at their replacements [FND-4911] (#4909) (by @cmgrote in [a6a6a08](https://github.com/atlanhq/application-sdk/commit/a6a6a08))

### Chores

- rewrite v2 SQL metadata imports to SqlApp, keep one base-name table, and run check_migration on the stdlib alone [FND-4915] (#4903) (by @cmgrote in [25a7a13](https://github.com/atlanhq/application-sdk/commit/25a7a13))
- allowlist CVE-2026-128089 (HIGH 30d SLA) (#4910) (by @atlan-app-fleet[bot] in [4256849](https://github.com/atlanhq/application-sdk/commit/4256849))
- raise the dnspython floor to 2.9.2 as a constraint to clear CVE-2026-128089 (#4917) (by @cmgrote in [cd398ed](https://github.com/atlanhq/application-sdk/commit/cd398ed))
- update dependency pyatlan to >=11.7.1,<12 (#4916) (by @renovate[bot] in [5b6a578](https://github.com/atlanhq/application-sdk/commit/5b6a578))
- update dependency loguru to >=0.8.0,<0.9.0 (#4912) (by @renovate[bot] in [658d8c5](https://github.com/atlanhq/application-sdk/commit/658d8c5))
- clear 1 vulnerability (authlib) (#4935) (by @connectivity-ai[bot] in [01e87d9](https://github.com/atlanhq/application-sdk/commit/01e87d9))


## v3.57.0 (November 13, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.56.0...v3.57.0

### Features

- RecordSkipped lets a sync mapper hand a skipped record to skip_record [FND-4963] (#4876) (by @cmgrote in [d26e571](https://github.com/atlanhq/application-sdk/commit/d26e571))
- serve the API host's config and file routes through obstore on S3, GCS and Azure Blob [FND-4964] (#4877) (by @cmgrote in [6fbed63](https://github.com/atlanhq/application-sdk/commit/6fbed63))
- publish the worker's activity-slot limit as a gauge [FND-4988] (#4893) (by @TechyMT in [3badf1d](https://github.com/atlanhq/application-sdk/commit/3badf1d))

### Bug Fixes

- log and flag a failing app exit instead of dying on errexit [FND-4893] (#4860) (by @cmgrote in [db3a5ec](https://github.com/atlanhq/application-sdk/commit/db3a5ec))
- read every typed env var through one tolerant parser so an empty or malformed value no longer crashes import [FND-4891] (#4862) (by @cmgrote in [60580e6](https://github.com/atlanhq/application-sdk/commit/60580e6))
- serve APPLICATION_MODE lazily so an unrecognised value no longer stops the SDK importing [FND-4890] (#4867) (by @cmgrote in [3db2729](https://github.com/atlanhq/application-sdk/commit/3db2729))
- deprecate DaprPubSub.subscribe, which never delivers, and the unimplemented binding shapes [FND-4892] (#4861) (by @cmgrote in [ec21c48](https://github.com/atlanhq/application-sdk/commit/ec21c48))
- remove the retention sweep that never deleted from the object store [FND-4889] (#4868) (by @cmgrote in [dde70f8](https://github.com/atlanhq/application-sdk/commit/dde70f8))
- confirm a bodiless HEAD 404 with a listing at every site where a miss is exceptional [FND-4896] (#4869) (by @cmgrote in [e5d5bc8](https://github.com/atlanhq/application-sdk/commit/e5d5bc8))
- deprecate needs_lock, which has no effect in v3, and the Redis clients [FND-4888] (#4863) (by @cmgrote in [8261491](https://github.com/atlanhq/application-sdk/commit/8261491))
- route ObjectStoreMetricExporter through the shared observability writer [FND-4895] (#4871) (by @cmgrote in [fa5a9d1](https://github.com/atlanhq/application-sdk/commit/fa5a9d1))
- redact and cap the Temporal failure message at the activity boundary [FND-4894] (#4872) (by @cmgrote in [a4b4c66](https://github.com/atlanhq/application-sdk/commit/a4b4c66))
- exit with a stack dump when the event loop stalls (#4847) (by @TechyMT in [cf7c78f](https://github.com/atlanhq/application-sdk/commit/cf7c78f))
- type WorkerTokenRefreshEventData as the strings token_refresh sends, and build the event from it [FND-4897] (#4873) (by @cmgrote in [597a53b](https://github.com/atlanhq/application-sdk/commit/597a53b))

### Chores

- hold pymdown-extensions below 13 until requires-python reaches 3.11.5 (#4875) (by @cmgrote in [c20c5aa](https://github.com/atlanhq/application-sdk/commit/c20c5aa))
- update dependency pandera to >=0.36.0,<0.37.0 (#4890) (by @renovate[bot] in [b5964bb](https://github.com/atlanhq/application-sdk/commit/b5964bb))

### Other Changes

- test(observability): stop dropped sinks' flushes in AtlanObservability._reset_for_testing [FND-4966] (#4878) (by @cmgrote in [72bf39f](https://github.com/atlanhq/application-sdk/commit/72bf39f))


## v3.56.0 (November 11, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.55.3...v3.56.0

### Features

- deprecate the transformers helper modules and re-home the YAML-template helpers [FND-4690] (#4838) (by @cmgrote in [c8e5cd9](https://github.com/atlanhq/application-sdk/commit/c8e5cd9))
- capture skipped records as one run artifact and mark the run PARTIAL_SUCCESS [FND-4881] (#4852) (by @cmgrote in [e66422d](https://github.com/atlanhq/application-sdk/commit/e66422d))

### Bug Fixes

- size activity slots and the blocking pool from the container's limits [FND-4646] (#4822) (by @cmgrote in [4f3c8c7](https://github.com/atlanhq/application-sdk/commit/4f3c8c7))
- attribute per-activity CPU and memory by fair share, not whole-process window [FND-4640] (#4827) (by @cmgrote in [e54ed0e](https://github.com/atlanhq/application-sdk/commit/e54ed0e))
- install the tracer provider at startup so enabled traces export worker spans [FND-4642] (#4828) (by @cmgrote in [e7c5a09](https://github.com/atlanhq/application-sdk/commit/e7c5a09))
- fail /live when the poll loop is confirmed dead [FND-4641] (#4833) (by @cmgrote in [625782b](https://github.com/atlanhq/application-sdk/commit/625782b))
- combined-mode handler /ready mirrors the co-hosted worker's readiness [FND-4644] (#4835) (by @cmgrote in [fc575c9](https://github.com/atlanhq/application-sdk/commit/fc575c9))
- treat the credential_guid route as supported; stop the SDK tripping legacy_credential_ref's warning [FND-4691] (#4837) (by @cmgrote in [7c11461](https://github.com/atlanhq/application-sdk/commit/7c11461))
- accept the handler's FileUploadResponse in download_file_from_upload_response; deprecate the v2 server/fastapi surface [FND-4692] (#4841) (by @cmgrote in [4d9d1f9](https://github.com/atlanhq/application-sdk/commit/4d9d1f9))

### Performance

- serve the asset barrel lazily to keep pyatlan off the import path (#4795) (by @OnkarVO7 in [dfcd602](https://github.com/atlanhq/application-sdk/commit/dfcd602))
- import testing and testing.e2e lazily so CredentialBody stops loading pytest and Temporal [FND-4658] (#4853) (by @cmgrote in [a6b5f8a](https://github.com/atlanhq/application-sdk/commit/a6b5f8a))

### Refactoring

- deprecate app/ re-export shims, drop transfer no-ops, move arrow helper to common [FND-4693] (#4836) (by @cmgrote in [8ccf131](https://github.com/atlanhq/application-sdk/commit/8ccf131))
- move setup_routes, scale_data_generator and the parity CLI behind private modules with deprecated aliases [FND-4660] (#4842) (by @cmgrote in [66b4948](https://github.com/atlanhq/application-sdk/commit/66b4948))
- delete test_utils, make the full_dag deprecation gate-visible, deprecate BaseIntegrationTest and LogCollector [FND-4659] (#4851) (by @cmgrote in [18709d8](https://github.com/atlanhq/application-sdk/commit/18709d8))

### Chores

- clear 1 vulnerability (authlib) (#4845) (by @connectivity-ai[bot] in [44895a0](https://github.com/atlanhq/application-sdk/commit/44895a0))
- scope /audit-consumers to connector-pulse repos.json and clone instead of code search (#4843) (by @cmgrote in [9f871e7](https://github.com/atlanhq/application-sdk/commit/9f871e7))
- add --strict-markers, drop 1,025 redundant async marks and pytest-rerunfailures, render the BigQuery fixture from a contract [FND-4680] (#4854) (by @cmgrote in [588f57f](https://github.com/atlanhq/application-sdk/commit/588f57f))
- mirror tests/unit to the package and split the 9,241-line handler test_service.py by route area [FND-4679] (#4856) (by @cmgrote in [1cebefb](https://github.com/atlanhq/application-sdk/commit/1cebefb))
- anchor coverage exclude_lines so "pass" stops hiding create_worker from the gate [FND-4677] (#4859) (by @cmgrote in [c83396b](https://github.com/atlanhq/application-sdk/commit/c83396b))


## v3.55.3 (November 10, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.55.2...v3.55.3

### Bug Fixes

- bound every read of the Temporal core /metrics endpoint with one shared helper [FND-4643] (#4817) (by @cmgrote in [17899fc](https://github.com/atlanhq/application-sdk/commit/17899fc))
- carry activity metrics on the activity result so other workers and replays keep them [FND-4649] (#4818) (by @cmgrote in [47d90aa](https://github.com/atlanhq/application-sdk/commit/47d90aa))
- refresh the RDS IAM auth token on new SQL connections [FND-4647] (#4816) (by @cmgrote in [7af6581](https://github.com/atlanhq/application-sdk/commit/7af6581))
- deprecate the unwired Heracles helpers and CapacityPool, record one @observability metric, and stop installing debug handlers at import [FND-4650] (#4820) (by @cmgrote in [fbcb5c0](https://github.com/atlanhq/application-sdk/commit/fbcb5c0))
- derive every shutdown bound from one declared pod grace period [FND-4645] (#4821) (by @cmgrote in [cab7eb5](https://github.com/atlanhq/application-sdk/commit/cab7eb5))

### Refactoring

- run every periodic flush on one background loop with one shutdown bound [FND-4648] (#4819) (by @cmgrote in [cdfbbdb](https://github.com/atlanhq/application-sdk/commit/cdfbbdb))


## v3.55.2 (November 09, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.55.1...v3.55.2

### Bug Fixes

- stop flush_all spinning on a finished, still-tracked flush task [FND-4782] (#4801) (by @cmgrote in [e1d22e8](https://github.com/atlanhq/application-sdk/commit/e1d22e8))

### Chores

- update the pinned pkl toolchain to v0.33.0 (#4800) (by @renovate[bot] in [88748aa](https://github.com/atlanhq/application-sdk/commit/88748aa))


## v3.55.1 (November 06, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.55.0...v3.55.1

### Bug Fixes

- let a cancelled run_in_thread call stop its own thread, make is_cancelled report activity and per-call cancels, and stop the SDK's own offloads on cancel [FND-4707] (#4766) (by @sharma-shreyas in [5cffce6](https://github.com/atlanhq/application-sdk/commit/5cffce6))
- require the deployment object store and fail startup with a named config error (#4780) (by @connectivity-ai[bot] in [d95a018](https://github.com/atlanhq/application-sdk/commit/d95a018))
- route SDR disk pressure to the host volume operator (#4755) (by @connectivity-ai[bot] in [b74ec61](https://github.com/atlanhq/application-sdk/commit/b74ec61))
- When memory_limit is not passed, compute it from observability.cgroup.memory_limit_bytes(): min(2GiB, m (#4791) (by @mothership-ai[bot] in [ae784b1](https://github.com/atlanhq/application-sdk/commit/ae784b1))

### Chores

- update github-actions (#4749) (by @renovate[bot] in [24d3984](https://github.com/atlanhq/application-sdk/commit/24d3984))
- clear 3 vulnerabilities (authlib) (#4772) (by @connectivity-ai[bot] in [22553d3](https://github.com/atlanhq/application-sdk/commit/22553d3))
- replace fastapi[standard] with fastapi, uvicorn[standard] and python-multipart (#4774) (by @cmgrote in [90d3911](https://github.com/atlanhq/application-sdk/commit/90d3911))
- stop the Windows WinError 32 flake in the file-converter integration tests (#4782) (by @cmgrote in [908f162](https://github.com/atlanhq/application-sdk/commit/908f162))
- update github-actions (#4783) (by @renovate[bot] in [02b95ea](https://github.com/atlanhq/application-sdk/commit/02b95ea))
- update github-actions (#4786) (by @renovate[bot] in [bad9972](https://github.com/atlanhq/application-sdk/commit/bad9972))

### Other Changes

- [mitigation] fix(CONAT-7045): confirm a HEAD miss with a listing before rejecting a verify_refs handoff (#4767) (by @connectivity-ai[bot] in [5bda82e](https://github.com/atlanhq/application-sdk/commit/5bda82e))


## v3.55.0 (November 05, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.54.0...v3.55.0

### Features

- run_fault_isolated(fresh_child=True) runs on a single-use child [FND-4561] (#4739) (by @cmgrote in [6573eb3](https://github.com/atlanhq/application-sdk/commit/6573eb3))
- accept pandas 3 and pyarrow 26; Parquet text columns stay `string` [FND-4254] (#4742) (by @cmgrote in [b10ffd4](https://github.com/atlanhq/application-sdk/commit/b10ffd4))

### Bug Fixes

- make entrypoint.sh fall back to the Dockerfile's DAPR defaults (FND-4250) (#4723) (by @cmgrote in [3f5a3e0](https://github.com/atlanhq/application-sdk/commit/3f5a3e0))
- treat an empty JSON-list filter as no filter [FND-4559] (#4740) (by @cmgrote in [b59f7a3](https://github.com/atlanhq/application-sdk/commit/b59f7a3))
- drop aiohttp and never-imported packages; declare what the SDK imports [FND-4252] (#4752) (by @cmgrote in [d96f75f](https://github.com/atlanhq/application-sdk/commit/d96f75f))

### Performance

- importing the handler no longer loads temporalio or grpc [FND-4257] (#4741) (by @cmgrote in [f218e9a](https://github.com/atlanhq/application-sdk/commit/f218e9a))

### Chores

- delete the retired sdk-review and sdk-resolve scripts (#4722) (by @cmgrote in [65116dd](https://github.com/atlanhq/application-sdk/commit/65116dd))
- drop polyfill.io and unused MathJax from mkdocs.yml (#4720) (by @cmgrote in [9adc93f](https://github.com/atlanhq/application-sdk/commit/9adc93f))
- pin every self-reference @main and delete superseded reusables (#4725) (by @cmgrote in [4fdbb9c](https://github.com/atlanhq/application-sdk/commit/4fdbb9c))
- replace isort with ruff import sorting and track pre-commit hooks with Renovate (#4727) (by @cmgrote in [d8a2e5c](https://github.com/atlanhq/application-sdk/commit/d8a2e5c))
- update pre-commit hook robertcraigie/pyright-python to v1.1.414 (#4729) (by @renovate[bot] in [7a1dec1](https://github.com/atlanhq/application-sdk/commit/7a1dec1))
- update pre-commit hook compilerla/conventional-pre-commit to v4.5.0 (#4730) (by @renovate[bot] in [048ab17](https://github.com/atlanhq/application-sdk/commit/048ab17))
- update pre-commit hook pre-commit/pre-commit-hooks to v6 (#4733) (by @renovate[bot] in [3b73ba4](https://github.com/atlanhq/application-sdk/commit/3b73ba4))
- test_hung_connection_string_is_typed_timeout (FND-4555) (#4737) (by @cmgrote in [c91e559](https://github.com/atlanhq/application-sdk/commit/c91e559))
- update dependency ubuntu to v26 (#4747) (by @renovate[bot] in [bea4425](https://github.com/atlanhq/application-sdk/commit/bea4425))
- guard that AppError routing identity stays on the class (#4759) (by @cmgrote in [13010e9](https://github.com/atlanhq/application-sdk/commit/13010e9))
- add a rerunnable staleness audit of atlan-application-sdk consumer repos [FND-4704] (#4762) (by @cmgrote in [5a5c897](https://github.com/atlanhq/application-sdk/commit/5a5c897))
- test conformance against this tree's SDK and declare Python 3.11-3.14 on all three packages [FND-4256] (#4763) (by @cmgrote in [4ee8480](https://github.com/atlanhq/application-sdk/commit/4ee8480))

### Other Changes

- revert: "treat an empty JSON-list filter as no filter" [FND-4559] (#4740) (#4743) (by @cmgrote in [9b6785e](https://github.com/atlanhq/application-sdk/commit/9b6785e))


## v3.54.0 (November 03, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.53.2...v3.54.0

### Features

- validate workflow config and required credentials at submission (FND-501, FND-502) (#4677) (by @cmgrote in [7fa5e93](https://github.com/atlanhq/application-sdk/commit/7fa5e93))

### Bug Fixes

- reap idle fault-isolation children and size the pool from the CPU quota [FND-4278] (#4692) (by @cmgrote in [da8b362](https://github.com/atlanhq/application-sdk/commit/da8b362))
- never let sizing telemetry replace a finished activity's outcome [FND-4281] (#4689) (by @cmgrote in [b3e60a2](https://github.com/atlanhq/application-sdk/commit/b3e60a2))
- track and bound flush tasks, loop-handler flushes and Segment queue [FND-4283] (#4691) (by @cmgrote in [89d46ac](https://github.com/atlanhq/application-sdk/commit/89d46ac))
- apply the SDK SSL context to BaseClient's shared transport [FND-4276] (#4688) (by @cmgrote in [1f4a730](https://github.com/atlanhq/application-sdk/commit/1f4a730))
- one path normaliser, AzureClient teardown, idempotent lock acquire, late heartbeat [FND-4285] (#4693) (by @cmgrote in [8223361](https://github.com/atlanhq/application-sdk/commit/8223361))
- a missing Dapr secret fails after one request, and event auth stops re-fetching it [FND-4279] (#4690) (by @cmgrote in [4114a8e](https://github.com/atlanhq/application-sdk/commit/4114a8e))
- materialise path-less FileReferences under the run's scratch dir [FND-4282] (#4696) (by @cmgrote in [0a68d24](https://github.com/atlanhq/application-sdk/commit/0a68d24))
- typed-I/O and CloudStore fan-outs stop leaving siblings running after the first failure [FND-4277] (#4699) (by @cmgrote in [74f29b3](https://github.com/atlanhq/application-sdk/commit/74f29b3))
- keep lifecycle events at-least-once and dedupable by event_id [FND-4280] (#4697) (by @cmgrote in [3f373cd](https://github.com/atlanhq/application-sdk/commit/3f373cd))
- give each resolved credential file its own private path and remove it with the run [FND-4275] (#4698) (by @cmgrote in [db87206](https://github.com/atlanhq/application-sdk/commit/db87206))
- one jittered retry helper, resettable Dapr readiness gates, gateway-404 retry at the store seam (#4716) (by @cmgrote in [c7ecde8](https://github.com/atlanhq/application-sdk/commit/c7ecde8))

### Documentation

- keep the [tests] extra in the dev group in the pyproject example (#4679) (by @vaibhavatlan in [b593c60](https://github.com/atlanhq/application-sdk/commit/b593c60))

### Chores

- update atlanhq/application-sdk action to v3.53.2 (#4667) (by @renovate[bot] in [d922a82](https://github.com/atlanhq/application-sdk/commit/d922a82))
- sync daprd pin to 1.19.1 (#4668) (by @atlan-app-fleet[bot] in [08ed6ed](https://github.com/atlanhq/application-sdk/commit/08ed6ed))
- remove 2 resolved allowlist entries (#4671) (by @atlan-app-fleet[bot] in [070f5e8](https://github.com/atlanhq/application-sdk/commit/070f5e8))
- lock file maintenance (#4666) (by @renovate[bot] in [ef9a524](https://github.com/atlanhq/application-sdk/commit/ef9a524))
- lock file maintenance (#4674) (by @renovate[bot] in [28727e6](https://github.com/atlanhq/application-sdk/commit/28727e6))
- lock file maintenance (#4675) (by @renovate[bot] in [9b00d71](https://github.com/atlanhq/application-sdk/commit/9b00d71))
- lock file maintenance (#4681) (by @renovate[bot] in [1c5c522](https://github.com/atlanhq/application-sdk/commit/1c5c522))
- lock file maintenance (#4686) (by @renovate[bot] in [9e748d2](https://github.com/atlanhq/application-sdk/commit/9e748d2))
- test_worker_health_settles_after_a_slow_start (#4694) (by @cmgrote in [d9494ed](https://github.com/atlanhq/application-sdk/commit/d9494ed))
- lock file maintenance (#4687) (by @renovate[bot] in [7cfbd51](https://github.com/atlanhq/application-sdk/commit/7cfbd51))
- lock file maintenance (#4701) (by @renovate[bot] in [9be009e](https://github.com/atlanhq/application-sdk/commit/9be009e))
- update dependency pyatlan to >=11.7.0,<12 (#4709) (by @renovate[bot] in [35fccb2](https://github.com/atlanhq/application-sdk/commit/35fccb2))
- add APP-SCOPE-001 for client defaults changed for one server (#4710) (by @connectivity-ai[bot] in [4c3b9ef](https://github.com/atlanhq/application-sdk/commit/4c3b9ef))
- lock file maintenance (#4704) (by @renovate[bot] in [1222a14](https://github.com/atlanhq/application-sdk/commit/1222a14))
- lock file maintenance (#4713) (by @renovate[bot] in [c292ed7](https://github.com/atlanhq/application-sdk/commit/c292ed7))
- SSH-sign every bot commit, committing as atlan-ci (#4715) (by @vaibhavatlan in [6b5b5d5](https://github.com/atlanhq/application-sdk/commit/6b5b5d5))


## v3.53.2 (November 01, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.53.1...v3.53.2

### Bug Fixes

- FND-4313 v3 upgrade guide sends SQL metadata to SqlApp, query logs to App (#4552) (by @sachi-atlan in [d78c39e](https://github.com/atlanhq/application-sdk/commit/d78c39e))

### Chores

- publish the SDK's CVE floors so apps inherit them (FND-4439) (#4628) (by @vaibhavatlan in [63f643f](https://github.com/atlanhq/application-sdk/commit/63f643f))
- remove 1 resolved allowlist entry (#4637) (by @atlan-app-fleet[bot] in [aec4504](https://github.com/atlanhq/application-sdk/commit/aec4504))
- update github-actions (#4630) (by @renovate[bot] in [85de30f](https://github.com/atlanhq/application-sdk/commit/85de30f))
- lock file maintenance (#4601) (by @renovate[bot] in [c8f7ad9](https://github.com/atlanhq/application-sdk/commit/c8f7ad9))
- remove 1 resolved allowlist entry (#4639) (by @atlan-app-fleet[bot] in [37ac75f](https://github.com/atlanhq/application-sdk/commit/37ac75f))
- lock file maintenance (#4640) (by @renovate[bot] in [da51734](https://github.com/atlanhq/application-sdk/commit/da51734))
- lock file maintenance (#4641) (by @renovate[bot] in [57b1eeb](https://github.com/atlanhq/application-sdk/commit/57b1eeb))
- allowlist CVE-2026-114613 (HIGH 30d SLA) (#4642) (by @atlan-app-fleet[bot] in [e3201ab](https://github.com/atlanhq/application-sdk/commit/e3201ab))
- lock file maintenance (#4643) (by @renovate[bot] in [1d0a335](https://github.com/atlanhq/application-sdk/commit/1d0a335))
- update dependency pyatlan to >=11.6.0,<12 (#4646) (by @renovate[bot] in [8fb2a6b](https://github.com/atlanhq/application-sdk/commit/8fb2a6b))
- lock file maintenance (#4644) (by @renovate[bot] in [5f8b4e7](https://github.com/atlanhq/application-sdk/commit/5f8b4e7))
- lock file maintenance (#4647) (by @renovate[bot] in [e8e18d7](https://github.com/atlanhq/application-sdk/commit/e8e18d7))
- sync daprd pin to 1.19.0 (#4653) (by @atlan-app-fleet[bot] in [bca3079](https://github.com/atlanhq/application-sdk/commit/bca3079))
- lock file maintenance (#4649) (by @renovate[bot] in [194933b](https://github.com/atlanhq/application-sdk/commit/194933b))
- allowlist CVE-2026-111943 (HIGH 30d SLA) (#4657) (by @atlan-app-fleet[bot] in [5bdef54](https://github.com/atlanhq/application-sdk/commit/5bdef54))
- lock file maintenance (#4655) (by @renovate[bot] in [41e0482](https://github.com/atlanhq/application-sdk/commit/41e0482))
- update dependency node to v26 (#4620) (by @renovate[bot] in [5941cc8](https://github.com/atlanhq/application-sdk/commit/5941cc8))
- lock file maintenance (#4658) (by @renovate[bot] in [5f6686a](https://github.com/atlanhq/application-sdk/commit/5f6686a))
- lock file maintenance (#4660) (by @renovate[bot] in [53b553a](https://github.com/atlanhq/application-sdk/commit/53b553a))
- lock file maintenance (#4663) (by @renovate[bot] in [373b763](https://github.com/atlanhq/application-sdk/commit/373b763))
- update non-critical python dependencies (#4519) (by @renovate[bot] in [28cc215](https://github.com/atlanhq/application-sdk/commit/28cc215))
- lock file maintenance (#4664) (by @renovate[bot] in [ac243c6](https://github.com/atlanhq/application-sdk/commit/ac243c6))


## v3.53.1 (October 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.53.0...v3.53.1

### Bug Fixes

- report a 401 from a customer store as AUTH, not PERMISSION (FND-4409) (#4613) (by @vaibhavatlan in [0510fc8](https://github.com/atlanhq/application-sdk/commit/0510fc8))
- block on a credential config the object store confirms missing (#4615) (by @mothership-ai[bot] in [81a2dec](https://github.com/atlanhq/application-sdk/commit/81a2dec))

### Chores

- update github-actions (#4609) (by @renovate[bot] in [f1b54c7](https://github.com/atlanhq/application-sdk/commit/f1b54c7))
- update astral-sh/setup-uv action to v10.3.3 (#4622) (by @renovate[bot] in [e7a7bbc](https://github.com/atlanhq/application-sdk/commit/e7a7bbc))
- allowlist CVE-2026-115905 (CRITICAL 7d SLA) (#4624) (by @atlan-app-fleet[bot] in [f00287d](https://github.com/atlanhq/application-sdk/commit/f00287d))
- require temporalio>=1.35.0 to clear the bundled zip crate CVE (BLDX-1670) (#4625) (by @vaibhavatlan in [6f362c8](https://github.com/atlanhq/application-sdk/commit/6f362c8))
- keep the LoopProbe bound until the load() budget worker records (FND-4438) (#4627) (by @vaibhavatlan in [3e39840](https://github.com/atlanhq/application-sdk/commit/3e39840))
- allowlist CVE-2026-116587 (HIGH 30d SLA) (#4634) (by @atlan-app-fleet[bot] in [bea5cc1](https://github.com/atlanhq/application-sdk/commit/bea5cc1))
- check serverResources against serverVpa, not the worker vpa (AUT-1232) (#4633) (by @OnkarVO7 in [e53f233](https://github.com/atlanhq/application-sdk/commit/e53f233))


## v3.53.0 (October 27, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.52.0...v3.53.0

### Features

- declared-source agent_json (format 2), normalized at ingress so apps need no change; refused refs go to the user [FND-4407] (#4610) (by @vaibhavatlan in [a276a30](https://github.com/atlanhq/application-sdk/commit/a276a30))

### Bug Fixes

- treat a store-rejected secret name as a literal in single-key probing (#4596) (by @SwarnadeepChatterjee in [b4252d3](https://github.com/atlanhq/application-sdk/commit/b4252d3))
- stage the cross-store copy under TEMPORARY_PATH, not /tmp (#4594) (by @connectivity-ai[bot] in [2bdc086](https://github.com/atlanhq/application-sdk/commit/2bdc086))
- time-boxed legacy single-key bridge keeps values the store rejects, with a deprecation warning [FND-4407] (#4611) (by @vaibhavatlan in [58ed83e](https://github.com/atlanhq/application-sdk/commit/58ed83e))

### Chores

- lock file maintenance (#4583) (by @renovate[bot] in [99d2a9d](https://github.com/atlanhq/application-sdk/commit/99d2a9d))
- sync daprd pin to 1.18.9 (#4587) (by @atlan-app-fleet[bot] in [cffbe16](https://github.com/atlanhq/application-sdk/commit/cffbe16))
- update atlanhq/application-sdk action to v3.52.0 (#4589) (by @renovate[bot] in [5dcd4b4](https://github.com/atlanhq/application-sdk/commit/5dcd4b4))
- update github-actions (#4591) (by @renovate[bot] in [2eaa597](https://github.com/atlanhq/application-sdk/commit/2eaa597))
- update dependency ubuntu to v26 (#4537) (by @renovate[bot] in [adb566a](https://github.com/atlanhq/application-sdk/commit/adb566a))
- lock file maintenance (#4590) (by @renovate[bot] in [c0b8968](https://github.com/atlanhq/application-sdk/commit/c0b8968))
- update the pinned pkl toolchain to v0.32.2 (#4539) (by @renovate[bot] in [77412e1](https://github.com/atlanhq/application-sdk/commit/77412e1))
- advance the drain test's clock only after the drain records each finish (FND-4359) (#4599) (by @cmgrote in [72aac03](https://github.com/atlanhq/application-sdk/commit/72aac03))
- lock file maintenance (#4600) (by @renovate[bot] in [7e5a4b2](https://github.com/atlanhq/application-sdk/commit/7e5a4b2))


## v3.52.0 (October 23, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.51.2...v3.52.0

### Features

- contain stranded run_in_thread calls per app (FND-2973) (#4217) (by @vaibhavatlan in [0aff20a](https://github.com/atlanhq/application-sdk/commit/0aff20a))
- let apps opt in to SQL-parent creation checks pyatlan 11.5.0 dropped (FND-4325) (#4578) (by @cmgrote in [079d968](https://github.com/atlanhq/application-sdk/commit/079d968))
- serve the host's config and file routes from GCS on GCP; 503, not an ejection, on Azure Blob (#4572) (by @SanilK2108 in [cc139b3](https://github.com/atlanhq/application-sdk/commit/cc139b3))
- compute a manifest per request through Handler.compute_manifest, on the worker and the host (#4573) (by @SanilK2108 in [78c5a8c](https://github.com/atlanhq/application-sdk/commit/78c5a8c))

### Bug Fixes

- stop the workflow-level retry on a task's non-retryable failure (FND-4307) (#4546) (by @cmgrote in [cfe44e8](https://github.com/atlanhq/application-sdk/commit/cfe44e8))
- stop the sizing sink's flush when a test resets it (FND-4334) (#4579) (by @cmgrote in [4651858](https://github.com/atlanhq/application-sdk/commit/4651858))
- FND-4314 JsonFileReader notice keeps pandas values; run() ids from App context (#4550) (by @sachi-atlan in [95cb1b4](https://github.com/atlanhq/application-sdk/commit/95cb1b4))
- single-key probing skips objectstore:// file references (#4582) (by @connectivity-ai[bot] in [09bb3b3](https://github.com/atlanhq/application-sdk/commit/09bb3b3))

### Chores

- remove 1 resolved allowlist entry (#4566) (by @atlan-app-fleet[bot] in [3a938c9](https://github.com/atlanhq/application-sdk/commit/3a938c9))
- lock file maintenance (#4568) (by @renovate[bot] in [de7f275](https://github.com/atlanhq/application-sdk/commit/de7f275))
- update atlanhq/application-sdk action to v3.51.2 (#4569) (by @renovate[bot] in [5380389](https://github.com/atlanhq/application-sdk/commit/5380389))
- lock file maintenance (#4570) (by @renovate[bot] in [5b485d2](https://github.com/atlanhq/application-sdk/commit/5b485d2))
- cut the unit leg's fixed costs — per-chunk gc.collect, fake-source shutdown poll, per-test mktemp — and report timing against a budget (FND-4304) (#4544) (by @cmgrote in [7fe9562](https://github.com/atlanhq/application-sdk/commit/7fe9562))
- lock file maintenance (#4571) (by @renovate[bot] in [13986f0](https://github.com/atlanhq/application-sdk/commit/13986f0))
- lock file maintenance (#4580) (by @renovate[bot] in [d4f2864](https://github.com/atlanhq/application-sdk/commit/d4f2864))

### Other Changes

- test(observability): stop test_record_metric_with_various_inputs racing the metrics flush thread (FND-4337) (#4581) (by @cmgrote in [83b6c80](https://github.com/atlanhq/application-sdk/commit/83b6c80))


## v3.51.2 (October 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.51.1...v3.51.2

### Bug Fixes

- bound teardown after the worker drains (#4516) (by @sriram-atlan in [ce36273](https://github.com/atlanhq/application-sdk/commit/ce36273))
- break OTLP self-log feedback loop and bound shutdown flush (#4520) (by @cmgrote in [9bf2a24](https://github.com/atlanhq/application-sdk/commit/9bf2a24))
- run per-entrypoint auth and metadata hooks over SDR (#4518) (by @cmgrote in [07e32eb](https://github.com/atlanhq/application-sdk/commit/07e32eb))
- stop unit tests leaking shared state across an xdist worker (FND-4236) (#4533) (by @cmgrote in [3e3a38a](https://github.com/atlanhq/application-sdk/commit/3e3a38a))
- make the daprd download atomic and retried, seed CI caches from main (FND-4241) (#4540) (by @cmgrote in [80b1b78](https://github.com/atlanhq/application-sdk/commit/80b1b78))
- stop each test idling 5s in the worker shutdown drain (FND-4305) (#4545) (by @cmgrote in [098461b](https://github.com/atlanhq/application-sdk/commit/098461b))

### Performance

- disable the RocksDB WAL in SpillableDict (FND-4087) (#4530) (by @cmgrote in [85b715a](https://github.com/atlanhq/application-sdk/commit/85b715a))

### Chores

- certifi>=2026.10.19 for the conformance lock and the api package (GHSA-6q48-6c7w-9gw2) (#4523) (by @vaibhavatlan in [826c15a](https://github.com/atlanhq/application-sdk/commit/826c15a))
- lock file maintenance (#4511) (by @renovate[bot] in [602bf46](https://github.com/atlanhq/application-sdk/commit/602bf46))
- stop passing tests from having to beat short timeouts (FND-4234) (#4531) (by @cmgrote in [7707a77](https://github.com/atlanhq/application-sdk/commit/7707a77))
- replace sleep-as-synchronisation with events and stop the fake source sharing its port on Windows (FND-4235) (#4532) (by @cmgrote in [0343469](https://github.com/atlanhq/application-sdk/commit/0343469))
- keep unit-test writes under tmp_path and pool children on one xdist worker (FND-4237) (#4536) (by @cmgrote in [f09cc90](https://github.com/atlanhq/application-sdk/commit/f09cc90))
- replace wall-clock timing asserts in unit tests with LoopProbe, frozen clocks and bounded waits (FND-4233) (#4535) (by @cmgrote in [f0b8d1d](https://github.com/atlanhq/application-sdk/commit/f0b8d1d))
- update github-actions (#4517) (by @renovate[bot] in [4aa533e](https://github.com/atlanhq/application-sdk/commit/4aa533e))
- lock file maintenance (#4525) (by @renovate[bot] in [ac3e6fa](https://github.com/atlanhq/application-sdk/commit/ac3e6fa))
- lock file maintenance (#4525) (by @renovate[bot] in [81151e9](https://github.com/atlanhq/application-sdk/commit/81151e9))
- update github-actions (#4549) (by @renovate[bot] in [bb72c43](https://github.com/atlanhq/application-sdk/commit/bb72c43))
- lock file maintenance (#4547) (by @renovate[bot] in [5d9ab0a](https://github.com/atlanhq/application-sdk/commit/5d9ab0a))
- raise filelock to 4.2.1 in the dev/test lock (FND-4322) (#4561) (by @cmgrote in [bb833e7](https://github.com/atlanhq/application-sdk/commit/bb833e7))
- raise pyatlan floor to 11.5.0 (#4560) (by @cmgrote in [6279dcc](https://github.com/atlanhq/application-sdk/commit/6279dcc))
- move conformance lock to authlib 1.9.1 (#4564) (by @cmgrote in [a21af5f](https://github.com/atlanhq/application-sdk/commit/a21af5f))
- lock file maintenance (#4557) (by @renovate[bot] in [7f8017d](https://github.com/atlanhq/application-sdk/commit/7f8017d))
- lock file maintenance (#4565) (by @renovate[bot] in [fb2edbb](https://github.com/atlanhq/application-sdk/commit/fb2edbb))


## v3.51.1 (October 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.51.0...v3.51.1

### Bug Fixes

- point grpcio at the system CA bundle in the base image (#4509) (by @vaibhavatlan in [756cd6c](https://github.com/atlanhq/application-sdk/commit/756cd6c))
- make chunked download heartbeat test deterministic on Windows (#4514) (by @cmgrote in [28fe257](https://github.com/atlanhq/application-sdk/commit/28fe257))

### Chores

- bump certifi to 2026.10.19 (GHSA-6q48-6c7w-9gw2) (#4506) (by @atlan-app-fleet[bot] in [6256a3b](https://github.com/atlanhq/application-sdk/commit/6256a3b))
- update github-actions (#4504) (by @renovate[bot] in [350dcbe](https://github.com/atlanhq/application-sdk/commit/350dcbe))
- lock file maintenance (#4503) (by @renovate[bot] in [793218c](https://github.com/atlanhq/application-sdk/commit/793218c))
- publish certifi>=2026.10.19 floor as an SDK dependency (GHSA-6q48-6c7w-9gw2) (#4513) (by @cmgrote in [4569658](https://github.com/atlanhq/application-sdk/commit/4569658))


## v3.51.0 (October 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.50.0...v3.51.0

### Features

- serve an app's real handler and metadata, config and file routes from the consolidated host (atlan-application-sdk-api) (#4058) (by @vaibhavatlan in [e563097](https://github.com/atlanhq/application-sdk/commit/e563097))

### Bug Fixes

- move STS AssumeRole off the loop and bound load() with a connect budget [FND-4083] (#4482) (by @cmgrote in [55100f9](https://github.com/atlanhq/application-sdk/commit/55100f9))
- offload the remaining blocking calls on the activity path [FND-4084] (#4501) (by @cmgrote in [2c7fc89](https://github.com/atlanhq/application-sdk/commit/2c7fc89))

### Chores

- update atlanhq/application-sdk action to v3.50.0 (#4485) (by @renovate[bot] in [4e3bb71](https://github.com/atlanhq/application-sdk/commit/4e3bb71))
- lock file maintenance (#4484) (by @renovate[bot] in [f6ebb5d](https://github.com/atlanhq/application-sdk/commit/f6ebb5d))
- lock file maintenance (#4488) (by @renovate[bot] in [992f579](https://github.com/atlanhq/application-sdk/commit/992f579))
- lock file maintenance (#4494) (by @renovate[bot] in [21e6e12](https://github.com/atlanhq/application-sdk/commit/21e6e12))
- lock file maintenance (#4496) (by @renovate[bot] in [973cd52](https://github.com/atlanhq/application-sdk/commit/973cd52))
- lock file maintenance (#4497) (by @renovate[bot] in [9b56d56](https://github.com/atlanhq/application-sdk/commit/9b56d56))
- lock file maintenance (#4499) (by @renovate[bot] in [918e02e](https://github.com/atlanhq/application-sdk/commit/918e02e))
- update dependency astral-sh/uv to v0.13.4 (#4490) (by @renovate[bot] in [bc31fdf](https://github.com/atlanhq/application-sdk/commit/bc31fdf))
- lock file maintenance (#4502) (by @renovate[bot] in [24afe06](https://github.com/atlanhq/application-sdk/commit/24afe06))
- allowlist GHSA-6q48-6c7w-9gw2 (CRITICAL 7d SLA) (#4505) (by @atlan-app-fleet[bot] in [5c1f13b](https://github.com/atlanhq/application-sdk/commit/5c1f13b))


## v3.50.0 (October 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.49.2...v3.50.0

### Features

- add HTTP status-to-leaf classifiers (#3976) (by @fyzanshaik-atlan in [6cb96a8](https://github.com/atlanhq/application-sdk/commit/6cb96a8))
- add raise_on_error to get_deployment_secret and resolve_credential_file [FND-4078] (#4449) (by @cmgrote in [7b25053](https://github.com/atlanhq/application-sdk/commit/7b25053))
- FND-4155 re-export Temporal ApplicationError as TemporalApplicationError (#4464) (by @sachi-atlan in [a49e2dd](https://github.com/atlanhq/application-sdk/commit/a49e2dd))

### Bug Fixes

- flush the sink owner's log buffer on error() from any logger [FND-4074] (#4430) (by @cmgrote in [90b5d72](https://github.com/atlanhq/application-sdk/commit/90b5d72))
- write console logs from a background thread [FND-4075] (#4434) (by @cmgrote in [b77fcd3](https://github.com/atlanhq/application-sdk/commit/b77fcd3))
- RollingFileWriter heartbeats reach Temporal, batch sizes are accurate [FND-4076] (#4435) (by @cmgrote in [7cc103f](https://github.com/atlanhq/application-sdk/commit/7cc103f))
- stop treating every Dapr ERR_SECRET_GET as not-found [FND-4077] (#4439) (by @cmgrote in [9dffd66](https://github.com/atlanhq/application-sdk/commit/9dffd66))
- classify BaseSQLClient.load failures by root cause (#4442) (by @cmgrote in [3410989](https://github.com/atlanhq/application-sdk/commit/3410989))
- stop upload_prefix uploading local .sha256 markers over store sidecars [CONAT-5039] (#4436) (by @mothership-ai[bot] in [243251a](https://github.com/atlanhq/application-sdk/commit/243251a))
- retry and classify the blobstorage gateway's transient "no Route matched" 404 (#4303) (by @connectivity-ai[bot] in [cfbfdff](https://github.com/atlanhq/application-sdk/commit/cfbfdff))
- redact URL query/fragment values and logged exceptions [FND-4149] (#4457) (by @cmgrote in [cc65aec](https://github.com/atlanhq/application-sdk/commit/cc65aec))
- show the block reason on the gate's ERROR row [CONNECT-3135] (#4463) (by @fyzanshaik-atlan in [9428e09](https://github.com/atlanhq/application-sdk/commit/9428e09))
- redact HTTP header and dict-repr secret forms [FND-4153] (#4465) (by @cmgrote in [fd3ee98](https://github.com/atlanhq/application-sdk/commit/fd3ee98))
- FND-4152 BaseMetadataExtractor notice names App for non-SQL sources (#4462) (by @sachi-atlan in [b8257f4](https://github.com/atlanhq/application-sdk/commit/b8257f4))
- don't retry a missing credential config as a sidecar outage (#4366) (by @connectivity-ai[bot] in [dddb812](https://github.com/atlanhq/application-sdk/commit/dddb812))
- BaseClient HTTP helpers raise typed errors and retry connect failures [FND-4079] (#4469) (by @cmgrote in [c1b3ef1](https://github.com/atlanhq/application-sdk/commit/c1b3ef1))

### Performance

- FND-4081 stop re-hashing FileReference inputs on the event loop (#4471) (by @cmgrote in [71286fa](https://github.com/atlanhq/application-sdk/commit/71286fa))
- FND-4082 bound in-flight transfer memory with one process-wide byte budget (#4479) (by @cmgrote in [b657ea6](https://github.com/atlanhq/application-sdk/commit/b657ea6))

### Chores

- lock file maintenance (#4426) (by @renovate[bot] in [2776e76](https://github.com/atlanhq/application-sdk/commit/2776e76))
- update atlanhq/application-sdk action to v3.49.2 (#4432) (by @renovate[bot] in [1eb6c7e](https://github.com/atlanhq/application-sdk/commit/1eb6c7e))
- lock file maintenance (#4433) (by @renovate[bot] in [58b36c0](https://github.com/atlanhq/application-sdk/commit/58b36c0))
- lock file maintenance (#4438) (by @renovate[bot] in [7182802](https://github.com/atlanhq/application-sdk/commit/7182802))
- update dependency pymdown-extensions to >=12,<12.4 (#4443) (by @renovate[bot] in [88f862a](https://github.com/atlanhq/application-sdk/commit/88f862a))
- update dependency poethepoet to >=0.49.0,<0.50.0 (#4444) (by @renovate[bot] in [ed680da](https://github.com/atlanhq/application-sdk/commit/ed680da))
- lock file maintenance (#4441) (by @renovate[bot] in [a2703ba](https://github.com/atlanhq/application-sdk/commit/a2703ba))
- bound the console-stall heartbeat gap above GIL contention [FND-4075] (#4447) (by @cmgrote in [8caf3c2](https://github.com/atlanhq/application-sdk/commit/8caf3c2))
- lock file maintenance (#4445) (by @renovate[bot] in [e346253](https://github.com/atlanhq/application-sdk/commit/e346253))
- lock file maintenance (#4448) (by @renovate[bot] in [e38aca5](https://github.com/atlanhq/application-sdk/commit/e38aca5))
- update dependency ruff to v0.17.1 (#4451) (by @renovate[bot] in [71c8ac9](https://github.com/atlanhq/application-sdk/commit/71c8ac9))
- update dependency obstore to >=0.12.0,<0.13.0 (#4452) (by @renovate[bot] in [d275ae1](https://github.com/atlanhq/application-sdk/commit/d275ae1))
- lock file maintenance (#4453) (by @renovate[bot] in [807346f](https://github.com/atlanhq/application-sdk/commit/807346f))
- lock file maintenance (#4456) (by @renovate[bot] in [b8a7de8](https://github.com/atlanhq/application-sdk/commit/b8a7de8))
- lock file maintenance (#4458) (by @renovate[bot] in [2d214bc](https://github.com/atlanhq/application-sdk/commit/2d214bc))
- lock file maintenance (#4459) (by @renovate[bot] in [ca76f42](https://github.com/atlanhq/application-sdk/commit/ca76f42))
- lock file maintenance (#4460) (by @renovate[bot] in [4f5ef6c](https://github.com/atlanhq/application-sdk/commit/4f5ef6c))
- lock file maintenance (#4466) (by @renovate[bot] in [c3d9b8c](https://github.com/atlanhq/application-sdk/commit/c3d9b8c))
- pin upload_prefix against the marker transfer.upload really writes [FND-4172] (#4480) (by @cmgrote in [65a6af7](https://github.com/atlanhq/application-sdk/commit/65a6af7))
- lock file maintenance (#4483) (by @renovate[bot] in [e280740](https://github.com/atlanhq/application-sdk/commit/e280740))


## v3.49.2 (October 16, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.49.1...v3.49.2

### Bug Fixes

- a 401/403 listing a bucket raises a non-retryable permission error (#4424) (by @connectivity-ai[bot] in [411ffa8](https://github.com/atlanhq/application-sdk/commit/411ffa8))

### Chores

- lock file maintenance (#4405) (by @renovate[bot] in [b6af691](https://github.com/atlanhq/application-sdk/commit/b6af691))
- FND-4018 make one-off timing flakes in the unit suite deterministic (#4407) (by @cmgrote in [4e631ab](https://github.com/atlanhq/application-sdk/commit/4e631ab))
- update atlanhq/application-sdk action to v3.49.1 (#4409) (by @renovate[bot] in [2f82429](https://github.com/atlanhq/application-sdk/commit/2f82429))
- lock file maintenance (#4410) (by @renovate[bot] in [21029ee](https://github.com/atlanhq/application-sdk/commit/21029ee))
- lock file maintenance (#4411) (by @renovate[bot] in [5902096](https://github.com/atlanhq/application-sdk/commit/5902096))
- lock file maintenance (#4425) (by @renovate[bot] in [21b1e6b](https://github.com/atlanhq/application-sdk/commit/21b1e6b))


## v3.49.1 (October 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.49.0...v3.49.1

### Bug Fixes

- FND-3938 resolve the bucket region for an S3 CloudStore with no region (#4390) (by @sachi-atlan in [663b217](https://github.com/atlanhq/application-sdk/commit/663b217))
- FND-3981 require MaxItems on set, tuple, Sequence and every other collection field (#4400) (by @cmgrote in [4fdac1f](https://github.com/atlanhq/application-sdk/commit/4fdac1f))

### Chores

- lock file maintenance (#4383) (by @renovate[bot] in [7516ed4](https://github.com/atlanhq/application-sdk/commit/7516ed4))
- update atlanhq/application-sdk action to v3.49.0 (#4387) (by @renovate[bot] in [7b22973](https://github.com/atlanhq/application-sdk/commit/7b22973))
- lock file maintenance (#4392) (by @renovate[bot] in [a5e0e1b](https://github.com/atlanhq/application-sdk/commit/a5e0e1b))
- lock file maintenance (#4397) (by @renovate[bot] in [5018717](https://github.com/atlanhq/application-sdk/commit/5018717))
- update github/codeql-action digest to 6f2ac81 (#4401) (by @renovate[bot] in [516927f](https://github.com/atlanhq/application-sdk/commit/516927f))
- lock file maintenance (#4399) (by @renovate[bot] in [4192ec5](https://github.com/atlanhq/application-sdk/commit/4192ec5))


## v3.49.0 (October 14, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.48.0...v3.49.0

### Features

- assert which asset types lineage connects (expected_lineage_edges) (#4380) (by @connectivity-ai[bot] in [54bee54](https://github.com/atlanhq/application-sdk/commit/54bee54))

### Chores

- lock file maintenance (#4377) (by @renovate[bot] in [59e6b1f](https://github.com/atlanhq/application-sdk/commit/59e6b1f))
- sync daprd pin to 1.18.7 (#4378) (by @atlan-app-fleet[bot] in [71f6686](https://github.com/atlanhq/application-sdk/commit/71f6686))
- update atlanhq/application-sdk action to v3.48.0 (#4382) (by @renovate[bot] in [3edd859](https://github.com/atlanhq/application-sdk/commit/3edd859))


## v3.48.0 (October 14, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.47.0...v3.48.0

### Features

- FND-3733 TreeSelectionExtractionInput for tree-picker filters (#4349) (by @sachi-atlan in [a678fce](https://github.com/atlanhq/application-sdk/commit/a678fce))

### Bug Fixes

- default root status to ACTIVE in entity_bytes [FND-3928] (#4372) (by @cmgrote in [8fccef5](https://github.com/atlanhq/application-sdk/commit/8fccef5))
- retry idempotent binding reads after the sidecar is warm, and name an empty cause (#4368) (by @connectivity-ai[bot] in [49f3677](https://github.com/atlanhq/application-sdk/commit/49f3677))
- ship log lines emitted from threads without an event loop [FND-3940] (#4136) (by @Lalit3716-atlan in [2fbe173](https://github.com/atlanhq/application-sdk/commit/2fbe173))
- FND-3938 drop childless S3 folder markers from object-store listings (#4374) (by @sachi-atlan in [a37f74f](https://github.com/atlanhq/application-sdk/commit/a37f74f))

### Chores

- lock file maintenance (#4360) (by @renovate[bot] in [bf21a13](https://github.com/atlanhq/application-sdk/commit/bf21a13))
- lock file maintenance (#4364) (by @renovate[bot] in [5f0f92d](https://github.com/atlanhq/application-sdk/commit/5f0f92d))
- lock file maintenance (#4365) (by @renovate[bot] in [693d1a5](https://github.com/atlanhq/application-sdk/commit/693d1a5))
- update github-actions (#4363) (by @renovate[bot] in [b02ce8d](https://github.com/atlanhq/application-sdk/commit/b02ce8d))
- lock file maintenance (#4367) (by @renovate[bot] in [80c542c](https://github.com/atlanhq/application-sdk/commit/80c542c))


## v3.47.0 (October 13, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.46.0...v3.47.0

### Features

- network source probes prototype and ADR-0021 source validation (#4358) (by @cmgrote in [4017e57](https://github.com/atlanhq/application-sdk/commit/4017e57))

### Bug Fixes

- stop cleanup_storage deleting keys read via App.download (#4346) (by @cmgrote in [e005c75](https://github.com/atlanhq/application-sdk/commit/e005c75))
- a null component metadata value is empty, not "None" (#4333) (by @connectivity-ai[bot] in [fb2d5bc](https://github.com/atlanhq/application-sdk/commit/fb2d5bc))

### Chores

- sync daprd pin to 1.18.5 (#4335) (by @atlan-app-fleet[bot] in [e7e5e1a](https://github.com/atlanhq/application-sdk/commit/e7e5e1a))
- lock file maintenance (#4334) (by @renovate[bot] in [cb9ca9e](https://github.com/atlanhq/application-sdk/commit/cb9ca9e))
- remove 2 resolved allowlist entries (#4339) (by @atlan-app-fleet[bot] in [4737571](https://github.com/atlanhq/application-sdk/commit/4737571))
- lock file maintenance (#4340) (by @renovate[bot] in [e7278fc](https://github.com/atlanhq/application-sdk/commit/e7278fc))
- hold Python runtime below 3.15 in Renovate (#4352) (by @cmgrote in [0cfe5fe](https://github.com/atlanhq/application-sdk/commit/0cfe5fe))
- update github-actions (#4329) (by @renovate[bot] in [40ea319](https://github.com/atlanhq/application-sdk/commit/40ea319))
- lock file maintenance (#4348) (by @renovate[bot] in [c0f51cb](https://github.com/atlanhq/application-sdk/commit/c0f51cb))
- update dependency pymdown-extensions to >=12,<12.3 (#4353) (by @renovate[bot] in [fa405bf](https://github.com/atlanhq/application-sdk/commit/fa405bf))
- lock file maintenance (#4355) (by @renovate[bot] in [c4a85a1](https://github.com/atlanhq/application-sdk/commit/c4a85a1))


## v3.46.0 (October 13, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.45.0...v3.46.0

### Features

- hand off directory FileReferences by manifest and honour a pinned prefix (FND-3762) (#4318) (by @cmgrote in [87f0bfa](https://github.com/atlanhq/application-sdk/commit/87f0bfa))
- bind parameters in BaseSQLClient.run_query (#4310) (by @AtMrun in [63c9b34](https://github.com/atlanhq/application-sdk/commit/63c9b34))

### Bug Fixes

- confirm connection-delete purged the seed root instead of deleting it from the runner [FND-3572] (#4300) (by @cmgrote in [90ab880](https://github.com/atlanhq/application-sdk/commit/90ab880))
- import correlation at module level so DEBUG boots don't deadlock (ARUN-1328) (#4313) (by @Lalit3716-atlan in [fa6e4a9](https://github.com/atlanhq/application-sdk/commit/fa6e4a9))
- concurrent requests on one BaseClient no longer close each other's connections; clients support `async with` (#4309) (by @connectivity-ai[bot] in [82644a5](https://github.com/atlanhq/application-sdk/commit/82644a5))
- terminate orphaned AE runs at teardown (#4305) (by @Dexters-Hub in [f50c050](https://github.com/atlanhq/application-sdk/commit/f50c050))
- hard gate blocks on a source that stays unavailable or rate-limited at its final attempt, a behaviour change (FND-3774) (#4324) (by @cmgrote in [b4e845b](https://github.com/atlanhq/application-sdk/commit/b4e845b))
- materialize download()/upload() refs from the store that holds them (FND-3795) (#4331) (by @cmgrote in [e6b3290](https://github.com/atlanhq/application-sdk/commit/e6b3290))

### Refactoring

- run App.upload through the persist engine — manifest, local markers, shared path guard (FND-3796) (#4332) (by @cmgrote in [f7db8f8](https://github.com/atlanhq/application-sdk/commit/f7db8f8))

### Chores

- lock file maintenance (#4287) (by @renovate[bot] in [d392ad4](https://github.com/atlanhq/application-sdk/commit/d392ad4))
- update atlanhq/application-sdk action to v3.45.0 (#4288) (by @renovate[bot] in [c4e8597](https://github.com/atlanhq/application-sdk/commit/c4e8597))
- lock file maintenance (#4290) (by @renovate[bot] in [94a2ad3](https://github.com/atlanhq/application-sdk/commit/94a2ad3))
- allowlist CVE-2026-78669, CVE-2026-97031 (HIGH 30d SLA) (#4294) (by @atlan-app-fleet[bot] in [bca3d6f](https://github.com/atlanhq/application-sdk/commit/bca3d6f))
- lock file maintenance (#4296) (by @renovate[bot] in [67d4824](https://github.com/atlanhq/application-sdk/commit/67d4824))
- lock file maintenance (#4299) (by @renovate[bot] in [74bef3b](https://github.com/atlanhq/application-sdk/commit/74bef3b))
- lock file maintenance (#4301) (by @renovate[bot] in [6a60f0d](https://github.com/atlanhq/application-sdk/commit/6a60f0d))
- lock file maintenance (#4311) (by @renovate[bot] in [81e19c5](https://github.com/atlanhq/application-sdk/commit/81e19c5))
- update non-critical python dependencies (#4251) (by @renovate[bot] in [4a51c25](https://github.com/atlanhq/application-sdk/commit/4a51c25))
- update non-critical python dependencies (#4326) (by @renovate[bot] in [c45afae](https://github.com/atlanhq/application-sdk/commit/c45afae))
- lock file maintenance (#4321) (by @renovate[bot] in [e7f6420](https://github.com/atlanhq/application-sdk/commit/e7f6420))
- lock file maintenance (#4327) (by @renovate[bot] in [ebb17d3](https://github.com/atlanhq/application-sdk/commit/ebb17d3))
- lock file maintenance (#4330) (by @renovate[bot] in [c41cdb6](https://github.com/atlanhq/application-sdk/commit/c41cdb6))


## v3.45.0 (October 09, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.44.0...v3.45.0

### Features

- flag qualifiedNames missing their connection prefix and same-connection orphans [FND-3523] (#4277) (by @cmgrote in [0015cbd](https://github.com/atlanhq/application-sdk/commit/0015cbd))
- integration kit runs on_complete() cleanup by default (#4281) (by @cmgrote in [836fbd3](https://github.com/atlanhq/application-sdk/commit/836fbd3))
- in-tenant object-store assertions for system-app suites (FND-3571) (#4271) (by @cmgrote in [9efcc92](https://github.com/atlanhq/application-sdk/commit/9efcc92))

### Bug Fixes

- reject empty or malformed connection_qualified_name before extraction [CONNECT-1738] (#3869) (by @SwarnadeepChatterjee in [8cd86d4](https://github.com/atlanhq/application-sdk/commit/8cd86d4))
- cleanup_storage never deletes a key a durable ref points at (#4280) (by @cmgrote in [ce779dc](https://github.com/atlanhq/application-sdk/commit/ce779dc))


## v3.44.0 (October 08, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.43.0...v3.44.0

### Features

- FND-3521 add TreeSelection, a payload-safe type for tree-widget selections (#4241) (by @cmgrote in [01cd774](https://github.com/atlanhq/application-sdk/commit/01cd774))
- SystemAppE2ETest submits straight to AE on an isolated system-app tenant pool (FND-3542) (#4249) (by @cmgrote in [3c3cf93](https://github.com/atlanhq/application-sdk/commit/3c3cf93))


## v3.43.0 (October 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.42.1...v3.43.0

### Features

- fleet-wide signals on warn-mode asset validation telemetry (FND-3495) (#4226) (by @cmgrote in [8b712ee](https://github.com/atlanhq/application-sdk/commit/8b712ee))

### Bug Fixes

- pin daprd internal gRPC port so it cannot take the API port (#4181) (by @mitshah-atlan in [1e0d547](https://github.com/atlanhq/application-sdk/commit/1e0d547))
- skip local sidecars when uploading a directory (#4222) (by @Dexters-Hub in [f444725](https://github.com/atlanhq/application-sdk/commit/f444725))


## v3.42.1 (October 06, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.42.0...v3.42.1

### Bug Fixes

- skip duplicate and never-created connection QNs in teardown (FND-3405) (#4197) (by @cmgrote in [1c4c0d4](https://github.com/atlanhq/application-sdk/commit/1c4c0d4))
- run the orphan pass over the whole upload_refs declaration (FND-3414) (#4198) (by @cmgrote in [5901772](https://github.com/atlanhq/application-sdk/commit/5901772))


## v3.42.0 (October 06, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.41.0...v3.42.0

### Features

- add a preflight gate warmup tier with a stateless warmup probe, PENDING verdicts and category-gated hard mode, plus driver-level read cancellation and a worker-free handler (FND-3237) (#4130) (by @cmgrote in [f6a0eaa](https://github.com/atlanhq/application-sdk/commit/f6a0eaa))

### Bug Fixes

- write local sidecars when persisting a directory FileReference (#4127) (by @cmgrote in [907728a](https://github.com/atlanhq/application-sdk/commit/907728a))
- FND-3272 classify a full volume during download as DiskFullError (#4145) (by @SwarnadeepChatterjee in [e0764aa](https://github.com/atlanhq/application-sdk/commit/e0764aa))
- keep run_query connect and close off the event loop, add conformance rule P054 (#4167) (by @fyzanshaik-atlan in [28e24be](https://github.com/atlanhq/application-sdk/commit/28e24be))
- raise FastAPI to 0.142.2 with native telemetry off and OTel 1.45 (#4131) (by @cmgrote in [46e1633](https://github.com/atlanhq/application-sdk/commit/46e1633))


## v3.41.0 (October 02, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.40.0...v3.41.0

### Features

- read memory limit from cgroup, repeat pressure warning (#4061) (by @SwarnadeepChatterjee in [1d43fb7](https://github.com/atlanhq/application-sdk/commit/1d43fb7))
- introduce CurrentStateStore with run-scoped state, and type the incremental contracts (#4074) (by @cmgrote in [20db225](https://github.com/atlanhq/application-sdk/commit/20db225))

### Bug Fixes

- exit when the worker teardown after a fatal error never finishes (#4057) (by @Lalit3716-atlan in [2093ddd](https://github.com/atlanhq/application-sdk/commit/2093ddd))
- harden storage primitives and fix incremental state correctness (#4070) (by @cmgrote in [e738386](https://github.com/atlanhq/application-sdk/commit/e738386))
- forward aws_external_id to STS AssumeRole in CloudStore S3 (#4108) (by @ashish-atlan in [9b3366a](https://github.com/atlanhq/application-sdk/commit/9b3366a))


## v3.40.0 (September 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.39.1...v3.40.0

### Features

- route workflow-input credentials centrally with route_credentials (#4029) (by @cmgrote in [5ef14b8](https://github.com/atlanhq/application-sdk/commit/5ef14b8))
- correct UI clickthrough and workflow-id uniqueness guidance (#4033) (by @cmgrote in [b784ee8](https://github.com/atlanhq/application-sdk/commit/b784ee8))


## v3.39.1 (September 27, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.39.0...v3.39.1

### Bug Fixes

- honour exclude_table_regex from the connector form in SqlApp (FND-2733) (#3955) (by @vaibhavatlan in [c6d47bd](https://github.com/atlanhq/application-sdk/commit/c6d47bd))
- FND-2570 bind activity log context instead of passing it to loguru format (#3987) (by @sachi-atlan in [b677246](https://github.com/atlanhq/application-sdk/commit/b677246))


## v3.39.0 (September 23, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.38.0...v3.39.0

### Features

- name the build in the App lifecycle messages, drop the log attributes (#3928) (by @vaibhavatlan in [db5da5f](https://github.com/atlanhq/application-sdk/commit/db5da5f))

### Bug Fixes

- redact secrets in lifecycle FAILED Body lines (#3924) (by @cmgrote in [735e8c2](https://github.com/atlanhq/application-sdk/commit/735e8c2))
- redact Azure SharedAccessKey and AccountKey values (#3937) (by @vaibhavatlan in [9ad05d8](https://github.com/atlanhq/application-sdk/commit/9ad05d8))
- strip pyatlan placeholder guid in entity_bytes (#3944) (by @cmgrote in [37a0fa5](https://github.com/atlanhq/application-sdk/commit/37a0fa5))
- FND-2501 carry a typed error on AuthOutput and surface it from test_auth (#3939) (by @sachi-atlan in [6105ad1](https://github.com/atlanhq/application-sdk/commit/6105ad1))
- redact the auth/preflight/metadata boundary logs (#3948) (by @vaibhavatlan in [e42af02](https://github.com/atlanhq/application-sdk/commit/e42af02))


## v3.38.0 (September 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.37.0...v3.38.0

### Features

- accept explicit credentials for the IAM-role RDS token path (#3905) (by @vaibhavatlan in [a649dc5](https://github.com/atlanhq/application-sdk/commit/a649dc5))
- name the failing check and its reason on outcome rows (CONNECT-1821) (#3901) (by @rishab-atlan in [2dd8e53](https://github.com/atlanhq/application-sdk/commit/2dd8e53))


## v3.37.0 (September 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.36.3...v3.37.0

### Features

- hold a restarted worker back, and only when something is coming (#3722) (by @TechyMT in [8940fcc](https://github.com/atlanhq/application-sdk/commit/8940fcc))

### Bug Fixes

- stamp sdk and app version on every lifecycle log line (#3872) (by @vaibhavatlan in [1533fca](https://github.com/atlanhq/application-sdk/commit/1533fca))
- emit a typed FailureCategory from the SDK's remaining untyped raise sites (#3857) (by @AtMrun in [45a8be1](https://github.com/atlanhq/application-sdk/commit/45a8be1))


## v3.36.3 (September 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.36.2...v3.36.3

### Bug Fixes

- restore the env lever the _resolve_gate_enforcement shim dropped (#3858) (by @cmgrote in [a7d0093](https://github.com/atlanhq/application-sdk/commit/a7d0093))


## v3.36.2 (September 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.36.1...v3.36.2

### Bug Fixes

- restore the last two names #3685 removed without a migration window (#3853) (by @cmgrote in [4fc1ce8](https://github.com/atlanhq/application-sdk/commit/4fc1ce8))


## v3.36.1 (September 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.36.0...v3.36.1

### Bug Fixes

- restore the gate symbols #3685 removed, as deprecated aliases (#3843) (by @cmgrote in [cd13c20](https://github.com/atlanhq/application-sdk/commit/cd13c20))


## v3.36.0 (September 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.35.0...v3.36.0

### Features

- split the APP_OWNER bucket with a failure.classified label (#3830) (by @AtMrun in [7a26a72](https://github.com/atlanhq/application-sdk/commit/7a26a72))

### Bug Fixes

- resolve the [] element step in both artifact validators (#3831) (by @AtMrun in [588f0b2](https://github.com/atlanhq/application-sdk/commit/588f0b2))
- treat one binding under two store names as a single store (#3832) (by @chaitanyaparaskar-atlan in [0683252](https://github.com/atlanhq/application-sdk/commit/0683252))
- type read-only / unwritable local-write OSError at the activity boundary (#3829) (by @Dexters-Hub in [af1a299](https://github.com/atlanhq/application-sdk/commit/af1a299))
- enforce the gate by origin and apply the mode to a dead frame (#3685) (by @fyzanshaik-atlan in [b9dc12d](https://github.com/atlanhq/application-sdk/commit/b9dc12d))


## v3.35.0 (September 17, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.34.3...v3.35.0

### Features

- let the e2e harness assert asset attribute values (FND-2094) (#3796) (by @cmgrote in [af57601](https://github.com/atlanhq/application-sdk/commit/af57601))
- own the transformed entity envelope on SqlApp (FND-2137) (#3805) (by @cmgrote in [1794546](https://github.com/atlanhq/application-sdk/commit/1794546))

### Bug Fixes

- stamp lastSync* on v3 asset-mapper output (FND-2097) (#3795) (by @cmgrote in [46dc8ac](https://github.com/atlanhq/application-sdk/commit/46dc8ac))
- stop the flattened envelope stripping a dict mapper's nulls (FND-2137) (#3806) (by @cmgrote in [691cb7a](https://github.com/atlanhq/application-sdk/commit/691cb7a))
- adopt pyatlan 11.3's explicit-null preservation (FND-2296) (#3814) (by @cmgrote in [bab6e78](https://github.com/atlanhq/application-sdk/commit/bab6e78))


## v3.34.3 (September 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.34.2...v3.34.3

### Bug Fixes

- raise instead of publishing raw source rows for an Asset mapper (FND-2056) (#3785) (by @cmgrote in [2c567bf](https://github.com/atlanhq/application-sdk/commit/2c567bf))
- wait out a pod that has not reconciled instead of failing the leg (#3788) (by @cmgrote in [ee7ac71](https://github.com/atlanhq/application-sdk/commit/ee7ac71))
- survive a blobstorage gateway that cannot reach Keycloak (FND-2076) (#3790) (by @cmgrote in [d07199c](https://github.com/atlanhq/application-sdk/commit/d07199c))


## v3.34.2 (September 14, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.34.1...v3.34.2

### Bug Fixes

- bake app_version + commit_sha into images and report them on worker events (#3746) (by @Lalit3716-atlan in [f6c9ee8](https://github.com/atlanhq/application-sdk/commit/f6c9ee8))
- carry heartbeat details across worker-eviction re-dispatch (#3757) (by @rishab-atlan in [1526b12](https://github.com/atlanhq/application-sdk/commit/1526b12))
- stop materialising an empty prefix as a single file (#3760) (by @vaibhavatlan in [ca06059](https://github.com/atlanhq/application-sdk/commit/ca06059))
- let DAPR_LOG_LEVEL win over LOG_LEVEL for forwarded daprd lines (#3721) (by @Lalit3716-atlan in [ea58297](https://github.com/atlanhq/application-sdk/commit/ea58297))


## v3.34.1 (September 10, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.34.0...v3.34.1

### Bug Fixes

- mirror metadata_template_key onto object_filter in sdr:fetch_metadata (#3748) (by @Lalit3716-atlan in [e55bf3b](https://github.com/atlanhq/application-sdk/commit/e55bf3b))
- publish directly to Event Ingress when the Dapr eventstore binding fails (#3745) (by @Lalit3716-atlan in [8abf16c](https://github.com/atlanhq/application-sdk/commit/8abf16c))


## v3.34.0 (September 10, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.33.2...v3.34.0

### Features

- declare SDK-owned asset artifacts with the model, not a hand-written envelope (#3725) (by @cmgrote in [2d85710](https://github.com/atlanhq/application-sdk/commit/2d85710))

### Bug Fixes

- surface the Dapr error body in BindingError (#3716) (by @Lalit3716-atlan in [9904283](https://github.com/atlanhq/application-sdk/commit/9904283))
- skip the teardown connection-delete when the run created nothing (#3723) (by @cmgrote in [c8b0d87](https://github.com/atlanhq/application-sdk/commit/c8b0d87))
- make the pkl pin one readable value so a local eval predicts CI (#3726) (by @cmgrote in [8532754](https://github.com/atlanhq/application-sdk/commit/8532754))
- stop asserting a worker claimed a stalled DAG node (#3734) (by @cmgrote in [7b96773](https://github.com/atlanhq/application-sdk/commit/7b96773))


## v3.33.2 (September 08, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.33.1...v3.33.2

### Bug Fixes

- bind `lazy` eagerly so the package export is the function, not its submodule (#3693) (by @prateek11rai in [d724b0e](https://github.com/atlanhq/application-sdk/commit/d724b0e))
- keep the transform tasks' FileReferences and verify the tree before handing the prefix on (#3700) (by @cmgrote in [02589f9](https://github.com/atlanhq/application-sdk/commit/02589f9))


## v3.33.1 (September 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.33.0...v3.33.1

### Bug Fixes

- FND-1766 submit the seed's DAG to AE, not through Heracles (#3684) (by @cmgrote in [08e1155](https://github.com/atlanhq/application-sdk/commit/08e1155))


## v3.33.0 (September 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.32.1...v3.33.0

### Features

- verify workflow-setup routes resolve on the tenant (FND-1667) (#3666) (by @cmgrote in [c6689e6](https://github.com/atlanhq/application-sdk/commit/c6689e6))
- seed lineage parents through publish, not pyatlan (FND-1648) (#3661) (by @hritika-atlan in [229babc](https://github.com/atlanhq/application-sdk/commit/229babc))
- correct the build-identity evidence, keep the argument (FND-1683) (#3673) (by @cmgrote in [750c913](https://github.com/atlanhq/application-sdk/commit/750c913))
- teardown through connection-delete, not a hand-rolled purge (FND-1724) (#3676) (by @cmgrote in [b3ba5ad](https://github.com/atlanhq/application-sdk/commit/b3ba5ad))

### Bug Fixes

- stop serving artifact_schemas.json as the setup form (FND-1682) (#3669) (by @cmgrote in [b0cd1b3](https://github.com/atlanhq/application-sdk/commit/b0cd1b3))
- setup-route check must assert the form renders, not just resolve (FND-1680) (#3668) (by @cmgrote in [69577e7](https://github.com/atlanhq/application-sdk/commit/69577e7))
- e2e version verify must stop reading its own input (FND-1684) (#3670) (by @cmgrote in [bd11110](https://github.com/atlanhq/application-sdk/commit/bd11110))
- tell a respelled setup-form field from a stale image (FND-1683) (#3675) (by @cmgrote in [796397e](https://github.com/atlanhq/application-sdk/commit/796397e))
- teardown must name no app, or its DAG is replaced (FND-1724) (#3677) (by @cmgrote in [affecc8](https://github.com/atlanhq/application-sdk/commit/affecc8))
- FND-1725 read the setup form from the app pod, past LM's cache (#3679) (by @sachi-atlan in [e9aabae](https://github.com/atlanhq/application-sdk/commit/e9aabae))


## v3.32.1 (September 04, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.32.0...v3.32.1

### Bug Fixes

- let HttpFakeSource bind beyond loopback (#3654) (by @vaibhavatlan in [0a6a298](https://github.com/atlanhq/application-sdk/commit/0a6a298))
- let HttpFakeSource serve TLS (#3657) (by @vaibhavatlan in [bb94049](https://github.com/atlanhq/application-sdk/commit/bb94049))


## v3.32.0 (September 02, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.31.0...v3.32.0

### Features

- FND-1125 integration-kit fidelity — workflow_id stamp, local-scratch fixture, pre-run guards, shared preflight capture (#3579) (by @sachi-atlan in [5325ecd](https://github.com/atlanhq/application-sdk/commit/5325ecd))
- persist the gate's verdict to the results store (CONNECT-1142) (#3529) (by @prateek11rai in [8f65ab4](https://github.com/atlanhq/application-sdk/commit/8f65ab4))

### Bug Fixes

- carry the backend verdict on storage failures instead of losing it (#3469) (by @vaibhavatlan in [fc02866](https://github.com/atlanhq/application-sdk/commit/fc02866))
- orphaned-attempt rows, gate heartbeat, crash-marked outcome rows (#3521) (by @fyzanshaik-atlan in [d5b1d21](https://github.com/atlanhq/application-sdk/commit/d5b1d21))


## v3.31.0 (August 31, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.30.0...v3.31.0

### Features

- shared integration conftest via integration_kit (FND-815, FND-817) (#3495) (by @sachi-atlan in [1a774f0](https://github.com/atlanhq/application-sdk/commit/1a774f0))
- HttpFakeSource and one volatile-field set (FND-816, FND-819) (#3496) (by @sachi-atlan in [63f6263](https://github.com/atlanhq/application-sdk/commit/63f6263))
- golden corpus, golden-diff assertion and fake-source pagination (FND-818, FND-820) (#3498) (by @sachi-atlan in [5017eed](https://github.com/atlanhq/application-sdk/commit/5017eed))
- opt-in artifact-storage verification in the gate + relocation-aware multipart probe (#3522) (by @SwarnadeepChatterjee in [a57bfce](https://github.com/atlanhq/application-sdk/commit/a57bfce))
- let one suite run N entrypoint DAGs against one connection (#3569) (by @cmgrote in [da1ed37](https://github.com/atlanhq/application-sdk/commit/da1ed37))

### Bug Fixes

- stop a reset of the logger init flags leaking to the next test (FND-976) (#3499) (by @cmgrote in [bfdc3af](https://github.com/atlanhq/application-sdk/commit/bfdc3af))
- forward stdlib logs without holding the InterceptHandler lock (ARUN-1218) (#3501) (by @tczhao in [f1fbc98](https://github.com/atlanhq/application-sdk/commit/f1fbc98))
- log gate blocks as ERROR with audience classification (FND-901) (#3492) (by @fyzanshaik-atlan in [22d2095](https://github.com/atlanhq/application-sdk/commit/22d2095))
- atomic FileReference materialisation and per-path lock (CONNECT-1126) (#3520) (by @fyzanshaik-atlan in [24ba8fd](https://github.com/atlanhq/application-sdk/commit/24ba8fd))


## v3.30.0 (August 28, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.29.0...v3.30.0

### Features

- scaffold application_sdk/testing/harness/ (FND-238) (#3433) (by @cmgrote in [997b697](https://github.com/atlanhq/application-sdk/commit/997b697))
- extract the harness's pure core — evaluators, budgets, identity (FND-239) (#3435) (by @cmgrote in [35dd101](https://github.com/atlanhq/application-sdk/commit/35dd101))
- collect per-activity resource usage for tier sizing (#3399) (by @OnkarVO7 in [66bfa01](https://github.com/atlanhq/application-sdk/commit/66bfa01))
- implement the harness's bounded-wait primitives (FND-227) (#3437) (by @cmgrote in [ed8e65b](https://github.com/atlanhq/application-sdk/commit/ed8e65b))
- land the typed Kubernetes cluster reader, retiring the kubectl reads (FND-241) (#3439) (by @cmgrote in [41ee8fa](https://github.com/atlanhq/application-sdk/commit/41ee8fa))
- land the Temporal readers for pollers and workflow status (FND-247) (#3440) (by @cmgrote in [9e9ba8a](https://github.com/atlanhq/application-sdk/commit/9e9ba8a))
- add a direct-to-task-queue workflow starter (FND-246) (#3460) (by @cmgrote in [3b44c0a](https://github.com/atlanhq/application-sdk/commit/3b44c0a))
- publish the harness lifecycle as async fixtures for composers (FND-244) (#3464) (by @cmgrote in [2b37fc7](https://github.com/atlanhq/application-sdk/commit/2b37fc7))
- land the AE starter, evidence with redaction, and teardown (FND-243) (#3462) (by @cmgrote in [318a860](https://github.com/atlanhq/application-sdk/commit/318a860))

### Bug Fixes

- make DatabaseSpec.connector_config_name a warned fallback (#3426) (by @cmgrote in [9f5b89e](https://github.com/atlanhq/application-sdk/commit/9f5b89e))
- one suffix rule for both NDJSON walk branches (.json/.jsonl/.ndjson) (#3434) (by @vaibhavatlan in [114eb15](https://github.com/atlanhq/application-sdk/commit/114eb15))
- avoid Segment flush in Temporal workflows [SYSAPPS-328] (#3447) (by @mothership-ai[bot] in [9f9ee1e](https://github.com/atlanhq/application-sdk/commit/9f9ee1e))
- drop pip/setuptools bootstrap wheels from the base image (4 High, 1 Medium) (#3463) (by @akshanshjaiswal-atlan in [6d7b133](https://github.com/atlanhq/application-sdk/commit/6d7b133))
- correct preflight failure routing, remediation, and copy (#3458) (by @Lalit3716-atlan in [c3ade68](https://github.com/atlanhq/application-sdk/commit/c3ade68))
- key agent credential ref-keys off auth_type, not a fixed basic | FND-923 (#3455) (by @hritika-atlan in [4beccc8](https://github.com/atlanhq/application-sdk/commit/4beccc8))


## v3.29.0 (August 25, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.28.3...v3.29.0

### Features

- assert the executed DAG is the app under test's (FND-129) (#3369) (by @cmgrote in [f61511e](https://github.com/atlanhq/application-sdk/commit/f61511e))
- support multi-entrypoint apps across the e2e and integration tiers (#3286) (by @cmgrote in [3af3bba](https://github.com/atlanhq/application-sdk/commit/3af3bba))
- name an AE submit that leaves {{credentialGuid}} unresolved (FND-656) (#3375) (by @hritika-atlan in [3867026](https://github.com/atlanhq/application-sdk/commit/3867026))
- artifact-validation wrapper skeleton + shared event-name registry (FND-684) (#3385) (by @cmgrote in [0e4fdd6](https://github.com/atlanhq/application-sdk/commit/0e4fdd6))
- require an artifact schema on every entrypoint FileReference (FND-687) (#3389) (by @cmgrote in [e68790c](https://github.com/atlanhq/application-sdk/commit/e68790c))
- ContractSource + ModelSource and the validate_artifact entry point (FND-686) (#3390) (by @cmgrote in [1f605d8](https://github.com/atlanhq/application-sdk/commit/1f605d8))
- NDJSON declared-fields validator, streaming and constant-memory (FND-688) (#3391) (by @cmgrote in [df79ce9](https://github.com/atlanhq/application-sdk/commit/df79ce9))
- accept legacy Temporal workflow types as inbound-only aliases (#3132) (by @fyzanshaik-atlan in [bd90391](https://github.com/atlanhq/application-sdk/commit/bd90391))
- parquet footer validator — read_schema diff, no rows read (FND-689) (#3392) (by @cmgrote in [d80c0bc](https://github.com/atlanhq/application-sdk/commit/d80c0bc))
- wire artifact validation into the FileReference interceptor, both sides, warn-only (FND-691) (#3409) (by @cmgrote in [2c3451b](https://github.com/atlanhq/application-sdk/commit/2c3451b))
- artifact-validation posture — soft/hard at worker build, posture event, would_block (FND-692) (#3415) (by @cmgrote in [0dba013](https://github.com/atlanhq/application-sdk/commit/0dba013))
- correct the flat agent-json row rationale (FND-846) (#3420) (by @cmgrote in [05793b0](https://github.com/atlanhq/application-sdk/commit/05793b0))
- mark testing/full_dag deprecated where connector authors actually look (#3421) (by @cmgrote in [cdc21a6](https://github.com/atlanhq/application-sdk/commit/cdc21a6))

### Bug Fixes

- chunk the teardown asset purge (FND-779) (#3376) (by @cmgrote in [e2ddcbb](https://github.com/atlanhq/application-sdk/commit/e2ddcbb))
- reconnect the Temporal client before a supervised restart (#3406) (by @Lalit3716-atlan in [a713d92](https://github.com/atlanhq/application-sdk/commit/a713d92))
- stop emitting health events while the poll loop is dead (#3407) (by @Lalit3716-atlan in [e12f5f1](https://github.com/atlanhq/application-sdk/commit/e12f5f1))
- wire the agent_json() hook on SQLAppE2ETest (FND-843) (#3416) (by @cmgrote in [ded0f2f](https://github.com/atlanhq/application-sdk/commit/ded0f2f))


## v3.28.3 (August 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.28.2...v3.28.3

### Bug Fixes

- recover an ambiguous submit instead of failing the leg (#3328) (by @cmgrote in [e714bb8](https://github.com/atlanhq/application-sdk/commit/e714bb8))
- name the wedged queue instead of blaming the node (FND-708) (#3345) (by @cmgrote in [875f088](https://github.com/atlanhq/application-sdk/commit/875f088))
- sandbox-safe pool resolution and e2e stall attribution (#3343) (by @fyzanshaik-atlan in [194b51f](https://github.com/atlanhq/application-sdk/commit/194b51f))


## v3.28.2 (August 20, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.28.1...v3.28.2

### Bug Fixes

- readiness-gate the AE submit on the tenant app pod (FND-402) (#3276) (by @hritika-atlan in [184ea05](https://github.com/atlanhq/application-sdk/commit/184ea05))
- normalise STS credential expiry to stdlib UTC for obstore | CONNECT-800 (#3285) (by @sachi-atlan in [5b0ab1a](https://github.com/atlanhq/application-sdk/commit/5b0ab1a))
- let the dual-write deployment leg express a same-store copy (FND-536) (#3280) (by @cmgrote in [0e5bedb](https://github.com/atlanhq/application-sdk/commit/0e5bedb))


## v3.28.1 (August 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.28.0...v3.28.1

### Bug Fixes

- bind app instance in tool registration and migrate to fastmcp 3.x API (#3251) (by @jblaze2908 in [c83b493](https://github.com/atlanhq/application-sdk/commit/c83b493))
- instrument the poll loop to identify a parked worker (ARUN-1127) (#3265) (by @cmgrote in [f3473b1](https://github.com/atlanhq/application-sdk/commit/f3473b1))
- gate loguru diagnose behind ATLAN_LOG_DIAGNOSE, default off (#3268) (by @cmgrote in [a83ec55](https://github.com/atlanhq/application-sdk/commit/a83ec55))
- index submodule __all__ re-exports (FND-439) (#3267) (by @cmgrote in [6738307](https://github.com/atlanhq/application-sdk/commit/6738307))


## v3.28.0 (August 14, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.27.2...v3.28.0

### Features

- ProgressTracker — progress token, keyed holds, injected clock (FND-283) (#3145) (by @cmgrote in [819fdb9](https://github.com/atlanhq/application-sdk/commit/819fdb9))
- stall watchdog in the auto-heartbeat loop (FND-286) (#3147) (by @cmgrote in [e8ea495](https://github.com/atlanhq/application-sdk/commit/e8ea495))
- reach the ProgressTracker from anywhere in the attempt (FND-287) (#3148) (by @cmgrote in [5c3c000](https://github.com/atlanhq/application-sdk/commit/5c3c000))
- framework mark_progress() hooks on the writer, emission and transfer loops (FND-288) (#3150) (by @cmgrote in [f7dc005](https://github.com/atlanhq/application-sdk/commit/f7dc005))
- holding_progress() — one context manager for opaque calls (FND-291) (#3157) (by @cmgrote in [b736afc](https://github.com/atlanhq/application-sdk/commit/b736afc))
- validate transfer integrity on both sides of every file transfer (FND-306) (#3171) (by @cmgrote in [cbb7c8b](https://github.com/atlanhq/application-sdk/commit/cbb7c8b))
- auto-hold every blocking offload so the watchdog never false-kills (FND-290) (#3158) (by @cmgrote in [04093bc](https://github.com/atlanhq/application-sdk/commit/04093bc))
- TaskStalledError and the stall branch in the cancellation handler (FND-289) (#3160) (by @cmgrote in [5313082](https://github.com/atlanhq/application-sdk/commit/5313082))
- warn-mode telemetry — the two shapes and the per-app work-list (FND-292) (#3177) (by @cmgrote in [c85bf51](https://github.com/atlanhq/application-sdk/commit/c85bf51))
- progress hooks, holds, allowances and the upgrade story (FND-295) (#3187) (by @cmgrote in [85b492e](https://github.com/atlanhq/application-sdk/commit/85b492e))
- bound the retry product, and alert on run length (FND-294) (#3198) (by @cmgrote in [a05d012](https://github.com/atlanhq/application-sdk/commit/a05d012))
- warn by default, with the 24h backstop in the same release (FND-296) (#3200) (by @cmgrote in [463ab03](https://github.com/atlanhq/application-sdk/commit/463ab03))

### Bug Fixes

- route the remaining event-loop starvation sites through run_in_thread (FND-282) (#3146) (by @cmgrote in [ba88c42](https://github.com/atlanhq/application-sdk/commit/ba88c42))
- close the two cancellation races in the offloaded parquet paths (FND-315) (#3179) (by @cmgrote in [3f0533b](https://github.com/atlanhq/application-sdk/commit/3f0533b))
- stage writer output and publish it at close (FND-317) (#3182) (by @cmgrote in [945c927](https://github.com/atlanhq/application-sdk/commit/945c927))
- report an exhausted Dapr sidecar wait as unreachable, not a cold-start race (CONNECT-841) (#3173) (by @fyzanshaik-atlan in [39ea699](https://github.com/atlanhq/application-sdk/commit/39ea699))
- strip the source prefix when downloading state trees (FND-340) (#3193) (by @cmgrote in [3a71507](https://github.com/atlanhq/application-sdk/commit/3a71507))
- atomic artifact writes + typed disk-full error (FND-318) (#3188) (by @cmgrote in [9bf7371](https://github.com/atlanhq/application-sdk/commit/9bf7371))
- treat a key that vanishes mid-delete as benign in delete_prefix (FND-341) (#3194) (by @cmgrote in [c6e0968](https://github.com/atlanhq/application-sdk/commit/c6e0968))


## v3.27.2 (August 12, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.27.1...v3.27.2

### Bug Fixes

- move psycopg2 tolerant decoding to the seam psycopg2 actually uses (#3008) (by @mothership-ai[bot] in [561ad5f](https://github.com/atlanhq/application-sdk/commit/561ad5f))
- make current-state/diff upload concurrency configurable (#3123) (by @zaman-atlan in [ce6ac80](https://github.com/atlanhq/application-sdk/commit/ce6ac80))
- parse JSON-string extra when flattening credentials (#3137) (by @praveenkmr in [3497c93](https://github.com/atlanhq/application-sdk/commit/3497c93))
- resolve binding secretKeyRef via auth.secretStore (#3105) (by @fyzanshaik-atlan in [2fe811a](https://github.com/atlanhq/application-sdk/commit/2fe811a))
- classify prime probe failures from the live exception (CNCT-197, CNCT-198) (#3118) (by @fyzanshaik-atlan in [e034498](https://github.com/atlanhq/application-sdk/commit/e034498))


## v3.27.1 (August 11, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.27.0...v3.27.1

### Bug Fixes

- stop casting all-null parquet columns to large_string (CNCT-80) (#3086) (by @zaman-atlan in [c1cbbe1](https://github.com/atlanhq/application-sdk/commit/c1cbbe1))
- filesystem-resolve bundle marketplace entrypoints for input-contract and bare-manifest (#3090) (by @Aryamanz29 in [02bed05](https://github.com/atlanhq/application-sdk/commit/02bed05))
- derive the queue name once, and stamp it into the served manifest (#3101) (by @cmgrote in [b1672ae](https://github.com/atlanhq/application-sdk/commit/b1672ae))


## v3.27.0 (August 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.26.1...v3.27.0

### Features

- run every e2e suite against an AWS/Azure/GCP tenant matrix (#2997) (by @cmgrote in [338595e](https://github.com/atlanhq/application-sdk/commit/338595e))
- worker-side sdr:* workflows (typed contracts) for heracles-native dispatch (#2914) (by @Lalit3716-atlan in [b3059cd](https://github.com/atlanhq/application-sdk/commit/b3059cd))
- make upload part size and concurrency configurable (#3051) (by @Lalit3716-atlan in [f11578e](https://github.com/atlanhq/application-sdk/commit/f11578e))

### Bug Fixes

- preserve typed AppError classification through format readers (#3031) (by @mothership-ai[bot] in [81afe6b](https://github.com/atlanhq/application-sdk/commit/81afe6b))
- offload pq.write_table() off the event loop in ParquetFileWriter (#3049) (by @zaman-atlan in [bdc0b13](https://github.com/atlanhq/application-sdk/commit/bdc0b13))
- is_populated() requires a secret reference, not just a name (#3061) (by @Dexters-Hub in [eaa6daf](https://github.com/atlanhq/application-sdk/commit/eaa6daf))
- keep unclassified SQL client read/query failures retryable at the Temporal boundary [CONAT-747] (#3054) (by @AtMrun in [e79db52](https://github.com/atlanhq/application-sdk/commit/e79db52))
- decode transformed assets with from_atlas_json so relationships survive (#3067) (by @AtMrun in [08c855a](https://github.com/atlanhq/application-sdk/commit/08c855a))
- ATLAN_SQL_USE_SERVER_SIDE_CURSOR opt-out was a no-op — parse the boolean properly [CONAT-747] (#3055) (by @AtMrun in [7508b59](https://github.com/atlanhq/application-sdk/commit/7508b59))
- honour retry_after on retryable responses instead of the fixed gap [FND-130] (#3068) (by @cmgrote in [53b967e](https://github.com/atlanhq/application-sdk/commit/53b967e))


## v3.26.1 (August 04, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.26.0...v3.26.1

### Bug Fixes

- warn on silently dropped template fields (#2977) (by @fyzanshaik-atlan in [76d5b2c](https://github.com/atlanhq/application-sdk/commit/76d5b2c))
- offload cleanup_files fs I/O to a thread and cap its heartbeat timeout (#2986) (by @zaman-atlan in [b2b405a](https://github.com/atlanhq/application-sdk/commit/b2b405a))
- offload tree-scale filesystem removals off the event loop (#2987) (by @cmgrote in [4a85397](https://github.com/atlanhq/application-sdk/commit/4a85397))
- stop single-key secret probing from exhausting activity budgets (#2989) (by @vaibhavatlan in [df22e2d](https://github.com/atlanhq/application-sdk/commit/df22e2d))


## v3.26.0 (August 03, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.25.1...v3.26.0

### Features

- serve the manifest over POST so fe_inputs escapes the query-string cap (CSA-539) (#2903) (by @OnkarVO7 in [dc71bc4](https://github.com/atlanhq/application-sdk/commit/dc71bc4))

### Bug Fixes

- distinguish a malformed filter from an injection, and fail undecodable input terminally (#2928) (by @fyzanshaik-atlan in [8f10c80](https://github.com/atlanhq/application-sdk/commit/8f10c80))


## v3.25.1 (July 31, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.25.0...v3.25.1

### Bug Fixes

- use duckdb API valid across the declared version range (#2940) (by @fyzanshaik-atlan in [83b9da0](https://github.com/atlanhq/application-sdk/commit/83b9da0))
- resolve log app_name per-entrypoint from workflow input (#2951) (by @vaibhavatlan in [1f2b24c](https://github.com/atlanhq/application-sdk/commit/1f2b24c))


## v3.25.0 (July 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.24.1...v3.25.0

### Features

- resolve agent-json credential references in SDR handler activities (#2877) (by @Lalit3716-atlan in [cf77d97](https://github.com/atlanhq/application-sdk/commit/cf77d97))
- add dapr.sidecar.wait.duration boot-time metric (#2891) (by @SanilK2108 in [d9010a3](https://github.com/atlanhq/application-sdk/commit/d9010a3))
- bulletproof correlation_id + readable lifecycle logs, provenance, trace ids, shutdown flush (#2900) (by @vaibhavatlan in [5d58c42](https://github.com/atlanhq/application-sdk/commit/5d58c42))

### Bug Fixes

- unify list[dict] keys; add migrate-off-daft skill (#2922) (by @fyzanshaik-atlan in [f234dd6](https://github.com/atlanhq/application-sdk/commit/f234dd6))
- raise the prime_sql_auth timeout from 60s to 120s (#2917) (by @Lalit3716-atlan in [aa36a01](https://github.com/atlanhq/application-sdk/commit/aa36a01))


## v3.24.1 (July 27, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.24.0...v3.24.1

### Bug Fixes

- apply gate mode to no-verdict outcomes; per-app enforced budget (CNCT-99) (#2896) (by @fyzanshaik-atlan in [f749a60](https://github.com/atlanhq/application-sdk/commit/f749a60))


## v3.24.0 (July 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.23.1...v3.24.0

### Features

- SDR full-DAG e2e harness enablement (source tiering, agent-mode payload, skip-tolerant gate, watchdog, split-ref) (#2639) (by @adityachoudhury-cloud in [c8dd097](https://github.com/atlanhq/application-sdk/commit/c8dd097))

### Bug Fixes

- de-flake rolling-writer time-rollover test (clock seam) (#2806) (by @cmgrote in [1b8d89a](https://github.com/atlanhq/application-sdk/commit/1b8d89a))
- make AtlanLoggerAdapter.__del__ teardown-safe (#2810) (by @cmgrote in [7f68ccf](https://github.com/atlanhq/application-sdk/commit/7f68ccf))
- resolve metric object stores lazily so a boot-time binding gap self-heals (BLDX-1567) (#2807) (by @cmgrote in [f049090](https://github.com/atlanhq/application-sdk/commit/f049090))
- run upload asset validation in an isolated child process (CNCT-85) (#2769) (by @fyzanshaik-atlan in [143e2d3](https://github.com/atlanhq/application-sdk/commit/143e2d3))


## v3.23.1 (July 20, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.23.0...v3.23.1

### Bug Fixes

- serve flat single-entrypoint manifest for ?entrypoint= requests (#2764) (by @cmgrote in [ec4955b](https://github.com/atlanhq/application-sdk/commit/ec4955b))
- per-app gate enforcement (soft default, hard opt-in) + check-matrix emission (#2751) (by @fyzanshaik-atlan in [d3b75af](https://github.com/atlanhq/application-sdk/commit/d3b75af))
- reconcile partial local dirs against source store in App.upload (#2762) (by @vaibhavatlan in [3998948](https://github.com/atlanhq/application-sdk/commit/3998948))
- encode credentials with quote() so passwords with spaces authenticate (#2778) (by @vaibhavatlan in [0310c42](https://github.com/atlanhq/application-sdk/commit/0310c42))
- emit structured asset-validation outcome to OTLP/ClickHouse (#2766) (by @cmgrote in [92e8aa0](https://github.com/atlanhq/application-sdk/commit/92e8aa0))
- default asset-validation-on-upload off pending isolation fix (CNCT-85) (#2783) (by @cmgrote in [84769c1](https://github.com/atlanhq/application-sdk/commit/84769c1))
- default-entrypoint /manifest fallback for multi-entrypoint apps (#2776) (by @adityachoudhury-cloud in [e27319e](https://github.com/atlanhq/application-sdk/commit/e27319e))


## v3.23.0 (July 17, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.22.1...v3.23.0

### Features

- pyatlan_v9-backed asset-write validation scaffold (BLDX-1555) (#2753) (by @cmgrote in [4d45073](https://github.com/atlanhq/application-sdk/commit/4d45073))

### Bug Fixes

- restart on fatal poll error instead of exiting (#2712) (by @mothership-ai[bot] in [df19f35](https://github.com/atlanhq/application-sdk/commit/df19f35))
- detect and recover from zombie worker (dead poll loop) (#2746) (by @cmgrote in [5c49815](https://github.com/atlanhq/application-sdk/commit/5c49815))
- resolve flat single-entrypoint configmap for app-id requests (fleet-wide blank setup wizard) (#2759) (by @cmgrote in [06a1e02](https://github.com/atlanhq/application-sdk/commit/06a1e02))


## v3.22.1 (July 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.22.0...v3.22.1

### Bug Fixes

- fail fast when no worker polls the extract task queue (#2660) (by @cmgrote in [798f9a6](https://github.com/atlanhq/application-sdk/commit/798f9a6))
- fail fast on invalid workflow input instead of retrying forever (#2690) (by @cmgrote in [aba1bd4](https://github.com/atlanhq/application-sdk/commit/aba1bd4))
- per-leg task-queue isolation for the matrix e2e suites (#2691) (by @cmgrote in [4c55e40](https://github.com/atlanhq/application-sdk/commit/4c55e40))
- embedded_dapr accepts a caller-supplied components_dir (#2689) (by @vaibhavatlan in [f6b3cb7](https://github.com/atlanhq/application-sdk/commit/f6b3cb7))
- BaseE2ETest.agent_spec falls back to run-id name instead of raising (#2700) (by @cmgrote in [a501e09](https://github.com/atlanhq/application-sdk/commit/a501e09))
- recognize AE 'Skipped' as a terminal DAG status (#2707) (by @cmgrote in [0bc35d5](https://github.com/atlanhq/application-sdk/commit/0bc35d5))
- make AE submit idempotent — never re-POST or track a skipped duplicate (#2708) (by @cmgrote in [322e316](https://github.com/atlanhq/application-sdk/commit/322e316))
- named credential refs for multi-credential apps + honest gate timeout (#2699) (by @fyzanshaik-atlan in [5601c68](https://github.com/atlanhq/application-sdk/commit/5601c68))
- execute pre-rendered queries without SQLAlchemy bind-param parsing (colon-safe) (#2722) (by @omkargade04 in [f8ce303](https://github.com/atlanhq/application-sdk/commit/f8ce303))
- forward Rust-core logs so Cloudflare 504 filter actually fires (BLDX-1277) (#2715) (by @praveenkmr in [6f947d3](https://github.com/atlanhq/application-sdk/commit/6f947d3))


## v3.22.0 (July 13, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.21.2...v3.22.0

### Features

- SDK-native pre-extraction gate (HYP-1883) (#2361) (by @fyzanshaik-atlan in [a6335e6](https://github.com/atlanhq/application-sdk/commit/a6335e6))
- SDR-QA gap coverage — obs upload + per-type asset counts (#2609) (by @adityachoudhury-cloud in [929cf18](https://github.com/atlanhq/application-sdk/commit/929cf18))
- enrich gate outcome event for connector-pulse dashboard (#2626) (by @fyzanshaik-atlan in [15acae0](https://github.com/atlanhq/application-sdk/commit/15acae0))
- app-agnostic filter matching (regex vs exact) (DISTR-855) (#2608) (by @adityachoudhury-cloud in [326b889](https://github.com/atlanhq/application-sdk/commit/326b889))

### Bug Fixes

- plumb custom CA and NO_PROXY into obstore (#2627) (by @louisnow in [7fa79cf](https://github.com/atlanhq/application-sdk/commit/7fa79cf))
- preserve full key path for empty-prefix CloudStore downloads (#2637) (by @chaitanyaatlan in [1c8db3f](https://github.com/atlanhq/application-sdk/commit/1c8db3f))
- don't scope the S3 cross-account STS session to the bucket region (#2636) (by @chaitanyaatlan in [6c9db25](https://github.com/atlanhq/application-sdk/commit/6c9db25))
- return from startup sidecar wait once daprd HTTP API is reachable (#2641) (by @fyzanshaik-atlan in [ede5f24](https://github.com/atlanhq/application-sdk/commit/ede5f24))
- SqlApp docstring teaches pyatlan_v9 .creator(), not a hand-built qualifiedName (#2651) (by @vaibhavatlan in [24a9735](https://github.com/atlanhq/application-sdk/commit/24a9735))


## v3.21.2 (July 09, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.21.1...v3.21.2

### Bug Fixes

- chunked, resumable, version-pinned object-store transfers on slow egress (BLDX-1513, BLDX-1523) (#2479) (by @vaibhavatlan in [87b0d5b](https://github.com/atlanhq/application-sdk/commit/87b0d5b))


## v3.21.1 (July 08, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.21.0...v3.21.1

### Bug Fixes

- add P031 rule for shared-default-executor offload (#2556) (by @cmgrote in [76d92b2](https://github.com/atlanhq/application-sdk/commit/76d92b2))
- accept pandas DataFrame in transform_metadata (#2585) (by @cmgrote in [c0f8c35](https://github.com/atlanhq/application-sdk/commit/c0f8c35))
- add opt-in two-store SDR posture to the full-DAG suite (#2586) (by @cmgrote in [bf87f36](https://github.com/atlanhq/application-sdk/commit/bf87f36))
- remediate error-handling, logging, and optimization findings (#2573) (by @cmgrote in [460d7f2](https://github.com/atlanhq/application-sdk/commit/460d7f2))
- two-store SDR guards (deployment + upstream) + real-cloud handoff (#2552) (by @adityachoudhury-cloud in [25b8f2d](https://github.com/atlanhq/application-sdk/commit/25b8f2d))


## v3.21.0 (July 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.20.3...v3.21.0

### Features

- add SourceUnavailableError for customer-controlled source systems (#2476) (by @araghuraman-atlan in [4ba7158](https://github.com/atlanhq/application-sdk/commit/4ba7158))
- route/card split, pools map, pool task routing (BLDX-1342, BLDX-1375, BLDX-1382) (#2351) (by @cmgrote in [b0c780b](https://github.com/atlanhq/application-sdk/commit/b0c780b))

### Bug Fixes

- wait for cold-starting sidecar + retry connection errors (fixes SDR e2e secret-fetch race) (#2467) (by @adityachoudhury-cloud in [892bb3d](https://github.com/atlanhq/application-sdk/commit/892bb3d))
- re-export Temporal client-side failure exceptions (#2516) (by @cmgrote in [c0c75f7](https://github.com/atlanhq/application-sdk/commit/c0c75f7))
- hash files off the event loop in materialize_file_reference (#2538) (by @chaitanyaatlan in [1e3d33d](https://github.com/atlanhq/application-sdk/commit/1e3d33d))
- retry agent secret-bundle fetch past a cold Dapr sidecar (fixes openapi e2e flake) (#2525) (by @adityachoudhury-cloud in [1805dfc](https://github.com/atlanhq/application-sdk/commit/1805dfc))


## v3.20.3 (July 01, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.20.2...v3.20.3

### Bug Fixes

- guard Temporal failure serialiser against deep/cyclic exception chains (BLDX-1512) (#2423) (by @cmgrote in [c59066a](https://github.com/atlanhq/application-sdk/commit/c59066a))
- narrow ParquetFileWriter inline-upload RuntimeError catch (#2442) (by @mothership-ai[bot] in [8551d32](https://github.com/atlanhq/application-sdk/commit/8551d32))


## v3.20.2 (June 30, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.20.1...v3.20.2

### Bug Fixes

- prefer _app_name over APPLICATION_NAME for output path derivation (#2380) (by @cmgrote in [f28312c](https://github.com/atlanhq/application-sdk/commit/f28312c))
- stamp deployment_name on every log record (#2383) (by @Lalit3716-atlan in [04eda87](https://github.com/atlanhq/application-sdk/commit/04eda87))
- add monotonic counter to partition filenames to prevent Windows clock-collision (#2411) (by @cmgrote in [6fa1dad](https://github.com/atlanhq/application-sdk/commit/6fa1dad))
- surface OOM kills immediately in logs (#2409) (by @cmgrote in [31ec533](https://github.com/atlanhq/application-sdk/commit/31ec533))


## v3.20.1 (June 26, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.20.0...v3.20.1

### Bug Fixes

- remove delete from preflight probe; use fixed key (#2347) (by @cmgrote in [9128001](https://github.com/atlanhq/application-sdk/commit/9128001))
- make %-style log args lazily evaluated (#2353) (by @cmgrote in [4fcc98b](https://github.com/atlanhq/application-sdk/commit/4fcc98b))
- forward daprd sidecar logs into the SDK pipeline (#2345) (by @Lalit3716-atlan in [06ba53c](https://github.com/atlanhq/application-sdk/commit/06ba53c))
- align App.upload() path with WORKFLOW_OUTPUT_PATH_TEMPLATE (#2364) (by @cmgrote in [3316da0](https://github.com/atlanhq/application-sdk/commit/3316da0))


## v3.20.0 (June 25, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.19.0...v3.20.0

### Features

- export TemporalExecutorBackend and RetryPolicy from package root (#2307) (by @cmgrote in [57b187b](https://github.com/atlanhq/application-sdk/commit/57b187b))
- expose TemporalClient and create_data_converter_for_app publicly (#2321) (by @cmgrote in [13af2c7](https://github.com/atlanhq/application-sdk/commit/13af2c7))
- remove daft entirely, replace with pyarrow/orjson/duckdb (#2300) (by @cmgrote in [41f32e1](https://github.com/atlanhq/application-sdk/commit/41f32e1))

### Bug Fixes

- Surface `defaultConnectorType` in configmap (#2319) (by @AngadSethi in [e84fd71](https://github.com/atlanhq/application-sdk/commit/e84fd71))
- isolate explicit Azure credentials from the host's ambient AZURE_* env (#2335) (by @chaitanyaatlan in [1b3b46b](https://github.com/atlanhq/application-sdk/commit/1b3b46b))


## v3.19.0 (June 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.18.0...v3.19.0

### Features

- dual-write App.upload artifacts to deployment + upstream stores (BLDX-1464) (#2267) (by @cmgrote in [4b3223e](https://github.com/atlanhq/application-sdk/commit/4b3223e))
- report dapr binding types on worker_start (#2278) (by @Lalit3716-atlan in [a615acf](https://github.com/atlanhq/application-sdk/commit/a615acf))

### Bug Fixes

- suppress SDK logger output during workflow replay (#2283) (by @cmgrote in [42d4b6f](https://github.com/atlanhq/application-sdk/commit/42d4b6f))


## v3.18.0 (June 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.17.3...v3.18.0

### Features

- fail-fast object-store access preflight for SDR mode (#2217) (by @cmgrote in [63ca79d](https://github.com/atlanhq/application-sdk/commit/63ca79d))

### Bug Fixes

- bump redis pin to <9.0.0 and pin socket_timeout=5 (#2203) (by @cmgrote in [4a41412](https://github.com/atlanhq/application-sdk/commit/4a41412))
- assume cross-account S3 role via STS provider in CloudStore (BLDX-1441) (#2195) (by @adityachoudhury-cloud in [5bea953](https://github.com/atlanhq/application-sdk/commit/5bea953))
- drive Dapr-component log level from ATLAN_ENABLE_* env vars (#2212) (by @mothership-ai[bot] in [9a22d26](https://github.com/atlanhq/application-sdk/commit/9a22d26))
- remediate blocking L004 violations (#2234) (by @cmgrote in [c1b0beb](https://github.com/atlanhq/application-sdk/commit/c1b0beb))
- use artifacts/apps/ prefix for SDR preflight probe key (#2239) (by @cmgrote in [85d45b3](https://github.com/atlanhq/application-sdk/commit/85d45b3))


## v3.17.3 (June 17, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.17.2...v3.17.3

### Bug Fixes

- honor HTTP(S)_PROXY for Temporal gRPC and obstore object storage (#2165) (by @louisnow in [9fb13b1](https://github.com/atlanhq/application-sdk/commit/9fb13b1))
- rename wire codes to follow leaf-category prefix rule (BLDX-1431) (#2177) (by @mothership-ai[bot] in [4de2e87](https://github.com/atlanhq/application-sdk/commit/4de2e87))
- extend _SUBMIT_TIMEOUT + TimeoutError retry to all AE write endpoints (#2178) (by @cmgrote in [49cd3c2](https://github.com/atlanhq/application-sdk/commit/49cd3c2))
- match `<id>-<entrypoint>.json` when frontend asks for bare `<id>` (#2168) (by @mananjain99 in [153136f](https://github.com/atlanhq/application-sdk/commit/153136f))


## v3.17.2 (June 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.17.1...v3.17.2

### Bug Fixes

- close rglob listing-race silent failure via safe_list_directory (PART-1148) (#2137) (by @prateek11rai in [04d0098](https://github.com/atlanhq/application-sdk/commit/04d0098))
- increase AE submit timeout to 120s to allow KEDA pod spin-up (#2150) (by @cmgrote in [c7caa71](https://github.com/atlanhq/application-sdk/commit/c7caa71))


## v3.17.1 (June 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.17.0...v3.17.1

### Bug Fixes

- redact secrets in logs and errors, encode connection params, owner-only download perms (#2073) (by @vaibhavatlan in [10ace2d](https://github.com/atlanhq/application-sdk/commit/10ace2d))
- update dependency faker to v40 (#2108) (by @renovate[bot] in [f28a057](https://github.com/atlanhq/application-sdk/commit/f28a057))
- grant security-events: write to conformance-ci.yaml (#2111) (by @cmgrote in [be651b5](https://github.com/atlanhq/application-sdk/commit/be651b5))
- address blocking error-handling checks (BLDX-1384) (#2123) (by @cmgrote in [d4fc38d](https://github.com/atlanhq/application-sdk/commit/d4fc38d))
- throttle lockFileMaintenance to at most twice per hour (#2131) (by @cmgrote in [014c2ad](https://github.com/atlanhq/application-sdk/commit/014c2ad))
- remediate WARN-tier E-series violations; promote E012 stdlib exceptions to typed errors (#2127) (by @cmgrote in [718c658](https://github.com/atlanhq/application-sdk/commit/718c658))
- replace invalid 'every 30 minutes' schedule with 'at any time' (#2133) (by @cmgrote in [48c1a3f](https://github.com/atlanhq/application-sdk/commit/48c1a3f))


## v3.17.0 (June 12, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.16.0...v3.17.0

### Bug Fixes

- include digest updates in github-actions automerge rule (#2051) (by @cmgrote in [11bf971](https://github.com/atlanhq/application-sdk/commit/11bf971))
- add requirements.txt to ignorePaths in repo config (#2062) (by @cmgrote in [0cb81cf](https://github.com/atlanhq/application-sdk/commit/0cb81cf))
- set rangeStrategy update-lockfile for uv manager (#2070) (by @cmgrote in [ad1b376](https://github.com/atlanhq/application-sdk/commit/ad1b376))
- ignore github-actions[bot] commits as external edits (#2071) (by @cmgrote in [1254358](https://github.com/atlanhq/application-sdk/commit/1254358))
- match Dapr S3 defaults — infer allow_http from http scheme + AWS_REGION fallback (#2085) (by @Lalit3716-atlan in [da425ec](https://github.com/atlanhq/application-sdk/commit/da425ec))
- normalize APITree filters in extraction inputs (#2024) (by @fyzanshaik-atlan in [cbc7777](https://github.com/atlanhq/application-sdk/commit/cbc7777))
- skip SARIF Security-tab upload in merge queue (#2097) (by @cmgrote in [c15fab0](https://github.com/atlanhq/application-sdk/commit/c15fab0))


## v3.16.0 (June 10, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.15.1...v3.16.0

### Features

- per-entrypoint compute_manifest hook for dynamic apps (#1629) (by @OnkarVO7 in [ff7ac8b](https://github.com/atlanhq/application-sdk/commit/ff7ac8b))
- make worker default_versioning_behavior configurable (default PINNED) (#2029) (by @TechyMT in [c5025d4](https://github.com/atlanhq/application-sdk/commit/c5025d4))
- emit per-activity cpu and memory cost metrics (#2030) (by @cmgrote in [c8ee9d8](https://github.com/atlanhq/application-sdk/commit/c8ee9d8))

### Bug Fixes

- use crane to copy large images GHCR → Docker Hub (#2020) (by @adityachoudhury-cloud in [d2dd1c0](https://github.com/atlanhq/application-sdk/commit/d2dd1c0))
- handle empty parquet (0 MicroPartitions) in batched daft reader (#2028) (by @nishantmunjal7 in [b5ed14e](https://github.com/atlanhq/application-sdk/commit/b5ed14e))
- close v2→v3 objectstore migration gaps (#2025) (by @cmgrote in [49fa19d](https://github.com/atlanhq/application-sdk/commit/49fa19d))
- suppress Cloudflare 504 long-poll noise from Temporal gRPC bridge (#2031) (by @cmgrote in [8a5ef78](https://github.com/atlanhq/application-sdk/commit/8a5ef78))
- remove postUpgradeTasks from shared preset (#2034) (by @cmgrote in [1e8b0b8](https://github.com/atlanhq/application-sdk/commit/1e8b0b8))
- bump e2e HTTP per-request timeout from 30s to 60s (#2035) (by @cmgrote in [a17fce0](https://github.com/atlanhq/application-sdk/commit/a17fce0))


## v3.15.1 (June 08, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.15.0...v3.15.1

### Bug Fixes

- bump dependencies and exclude sdk-version from capability manifest drift check (#2012) (by @cmgrote in [8ed4b09](https://github.com/atlanhq/application-sdk/commit/8ed4b09))


## v3.15.0 (June 05, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.14.0...v3.15.0

### Features

- recommend embedded_runtime pattern for v3 (#1955) (by @vaibhavatlan in [915977c](https://github.com/atlanhq/application-sdk/commit/915977c))
- align docs and skills with two-store storage architecture (ADR-0014) (#1982) (by @cmgrote in [44a113e](https://github.com/atlanhq/application-sdk/commit/44a113e))
- /workflows/v1/input-contract + default entrypoint resolution (#1965) (by @OnkarVO7 in [40d7e92](https://github.com/atlanhq/application-sdk/commit/40d7e92))
- App.upload FileReference fallback for cross-pod safety and SHA-256 dedup (BLDX-1377) (#2000) (by @cmgrote in [2ef2858](https://github.com/atlanhq/application-sdk/commit/2ef2858))

### Bug Fixes

- null-typed column safeguards at transformer + parquet reader (#1946) (by @vaibhavatlan in [6012944](https://github.com/atlanhq/application-sdk/commit/6012944))
- align embedded Dapr store roots with static components (#1952) (by @cmgrote in [f203fcf](https://github.com/atlanhq/application-sdk/commit/f203fcf))
- preserve ObjectStoreReadError classification in _download_files (#1959) (by @vaibhavatlan in [df95b55](https://github.com/atlanhq/application-sdk/commit/df95b55))
- install all dependency groups when running app unit tests (#1974) (by @mustafahasankhan in [bac2752](https://github.com/atlanhq/application-sdk/commit/bac2752))
- clearer Slack messages — label the app repo (#1977) (by @AtMrun in [1739a67](https://github.com/atlanhq/application-sdk/commit/1739a67))
- preserve metadata template routing key in MetadataInput (#1968) (by @fyzanshaik-atlan in [92e4657](https://github.com/atlanhq/application-sdk/commit/92e4657))
- harden key-type handling for None + non-primitive keys (#2001) (by @adityachoudhury-cloud in [d16878b](https://github.com/atlanhq/application-sdk/commit/d16878b))


## v3.14.0 (May 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.13.4...v3.14.0

### Features

- add SpillableDict utility to replace sqlitedict (CVE-2024-35515) (#1925) (by @adityachoudhury-cloud in [12ed6b1](https://github.com/atlanhq/application-sdk/commit/12ed6b1))
- source-agnostic full-DAG e2e harness under testing.e2e (#1928) (by @cmgrote in [17da250](https://github.com/atlanhq/application-sdk/commit/17da250))

### Bug Fixes

- auto-provision credentials before /start [HYP-1220] (#1847) (by @tanishkhot in [a965ecb](https://github.com/atlanhq/application-sdk/commit/a965ecb))
- use ATLAN_APPLICATION_NAME for token_refresh event payload (DISTR-517) (#1937) (by @Lalit3716-atlan in [ec1c271](https://github.com/atlanhq/application-sdk/commit/ec1c271))
- normalise legacy quoted-CSV filter values for v3.13 deny-list (HYP-1560) (#1938) (by @Aryamanz29 in [ecec32b](https://github.com/atlanhq/application-sdk/commit/ecec32b))
- route App.upload() to upstream store when configured (#1939) (by @cmgrote in [ac26e02](https://github.com/atlanhq/application-sdk/commit/ac26e02))
- allow credential resolution in SDR and non-SDR deployments (#1941) (by @cmgrote in [118a58d](https://github.com/atlanhq/application-sdk/commit/118a58d))


## v3.13.4 (May 28, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.13.3...v3.13.4

### Bug Fixes

- restore atlan.yaml timeout env vars as SDK fallbacks (#1888) (by @cmgrote in [127841b](https://github.com/atlanhq/application-sdk/commit/127841b))
- gate IPv4-resolver substitution on SDR mode only (DISTR-507 follow-up) (#1899) (by @Lalit3716-atlan in [de5214c](https://github.com/atlanhq/application-sdk/commit/de5214c))
- allow GCS binding to use ADC / Workload Identity (#1897) (by @avinash-ganta in [6127f1d](https://github.com/atlanhq/application-sdk/commit/6127f1d))
- translate all Dapr binding auth modes into obstore config + real-cloud integration tests (#1912) (by @cmgrote in [25cbd5f](https://github.com/atlanhq/application-sdk/commit/25cbd5f))


## v3.13.3 (May 27, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.13.2...v3.13.3

### Features

- rewrite heartbeat guidance (ARUN-764) (#1868) (by @tczhao in [bb83566](https://github.com/atlanhq/application-sdk/commit/bb83566))

### Bug Fixes

- correct token refresh scheduling for container clock drift (#1874) (by @cmgrote in [2f6cef7](https://github.com/atlanhq/application-sdk/commit/2f6cef7))


## v3.13.2 (May 25, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.13.1...v3.13.2

### Bug Fixes

- insert [tool.uv.sources] entry when absent instead of erroring (#1860) (by @Aryamanz29 in [376def3](https://github.com/atlanhq/application-sdk/commit/376def3))
- replace chained str.replace() with single-pass re.sub() in _prepare_sql (APP-2291) (#1863) (by @Aryamanz29 in [b918b8f](https://github.com/atlanhq/application-sdk/commit/b918b8f))
- only pass ExternalId to sts.assume_role when non-empty [HYP-1445] (#1856) (by @tanishkhot in [3b850c0](https://github.com/atlanhq/application-sdk/commit/3b850c0))
- unblock SDR Temporal connect — prefer IPv4 + fall back to v2 TLS env (DISTR-507) (#1857) (by @Lalit3716-atlan in [cb7dd47](https://github.com/atlanhq/application-sdk/commit/cb7dd47))
- enrich stdlib-bridge logs with app_name & context (BLDX-1297) (#1853) (by @saig214 in [1fe5629](https://github.com/atlanhq/application-sdk/commit/1fe5629))


## v3.13.1 (May 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.13.0...v3.13.1

### Bug Fixes

- pre-warm SQL auth cache before parallel extract burst (BLDX-1295) (#1835) (by @Aryamanz29 in [1a13c4c](https://github.com/atlanhq/application-sdk/commit/1a13c4c))
- replace git-cliff --bumped-version with native git log in release workflow (#1840) (by @cmgrote in [61b096d](https://github.com/atlanhq/application-sdk/commit/61b096d))
- replace git-cliff with Python script for contract-toolkit release (#1848) (by @cmgrote in [e0b999d](https://github.com/atlanhq/application-sdk/commit/e0b999d))
- resolve per-entrypoint output_type for /result from desc.workflow_type (#1849) (by @cmgrote in [c954afa](https://github.com/atlanhq/application-sdk/commit/c954afa))


## v3.13.0 (May 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.12.2...v3.13.0

### Features

- enable Temporal UI in embedded dev runtime (#1813) (by @fyzanshaik-atlan in [b450780](https://github.com/atlanhq/application-sdk/commit/b450780))
- metrics - add classified workflow failure counter for actionable alerts (#1810) (by @anuj-atlan in [f8032a1](https://github.com/atlanhq/application-sdk/commit/f8032a1))
- expose max_concurrent_workflow_tasks on create_worker (BLDX-1282) (#1820) (by @Aryamanz29 in [86b23cd](https://github.com/atlanhq/application-sdk/commit/86b23cd))
- opt-in raise_on_empty on UploadInput for fail-loud-on-zero-files (BLDX-1255) (#1821) (by @Aryamanz29 in [8d5bd6b](https://github.com/atlanhq/application-sdk/commit/8d5bd6b))
- fix raise_on_empty arg docstring in transfer.py (BLDX-1255) (#1822) (by @cmgrote in [e4a6ac2](https://github.com/atlanhq/application-sdk/commit/e4a6ac2))
- runtime interactions (@signal/@query/@update) on App subclasses, re-exported from application_sdk.app (BLDX-1283) (#1819) (by @Aryamanz29 in [4204b22](https://github.com/atlanhq/application-sdk/commit/4204b22))

### Bug Fixes

- suppress health/ready/metrics logs across mounts (BLDX-1292) (#1812) (by @saig214 in [9b76f46](https://github.com/atlanhq/application-sdk/commit/9b76f46))
- derive Segment userId per-tenant from labels (#1818) (by @anurag-atlan in [537ca06](https://github.com/atlanhq/application-sdk/commit/537ca06))
- hard-pin daft to 0.7.3 to prevent concurrency regression (#1823) (by @cmgrote in [797326f](https://github.com/atlanhq/application-sdk/commit/797326f))
- classify dict-shaped FailureDetails on workflow side (#1825) (by @anuj-atlan in [1a965ca](https://github.com/atlanhq/application-sdk/commit/1a965ca))
- scope git describe to SDK version tags only (#1829) (by @cmgrote in [27dc5a4](https://github.com/atlanhq/application-sdk/commit/27dc5a4))
- pin canonical storage paths so publish can discover them (BLDX-1281) (#1801) (by @Aryamanz29 in [91c76ce](https://github.com/atlanhq/application-sdk/commit/91c76ce))


## v3.12.2 (May 20, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.12.1...v3.12.2

### Bug Fixes

- resolve objectstore bindings once at exporter init (#1799) (by @cmgrote in [04e100d](https://github.com/atlanhq/application-sdk/commit/04e100d))
- read correlation_id from workflow args as back-compat priority (#1802) (by @louisnow in [92c8d01](https://github.com/atlanhq/application-sdk/commit/92c8d01))
- extend args-reading to typed Input objects (Pydantic / dataclass) (#1804) (by @louisnow in [ce1a22b](https://github.com/atlanhq/application-sdk/commit/ce1a22b))
- read .default uniformly in getInputPyField (#1803) (by @cmgrote in [23e08dd](https://github.com/atlanhq/application-sdk/commit/23e08dd))


## v3.12.1 (May 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.12.0...v3.12.1

### Bug Fixes

- repair objectstore metric reader temporality (#1780) (by @fyzanshaik-atlan in [f76098c](https://github.com/atlanhq/application-sdk/commit/f76098c))
- preserve correlation state on workflow replay (#1791) (by @louisnow in [5658e73](https://github.com/atlanhq/application-sdk/commit/5658e73))
- publish skipped when unit-tests-gate is skipped (#1794) (by @anurag-atlan in [f4d06ed](https://github.com/atlanhq/application-sdk/commit/f4d06ed))
- tighten SQL injection defenses in filter / marker paths (BLDX-518) (#1785) (by @Aryamanz29 in [882888e](https://github.com/atlanhq/application-sdk/commit/882888e))
- trailing dot after URL in unit-tests-gate annotation breaks the link (#1795) (by @anurag-atlan in [174393f](https://github.com/atlanhq/application-sdk/commit/174393f))
- demote storage upload/download success logs to DEBUG (#1796) (by @cmgrote in [5c3db7e](https://github.com/atlanhq/application-sdk/commit/5c3db7e))
- thread raw/transformed files via FileReference (BLDX-1281) (#1792) (by @Aryamanz29 in [7731fcd](https://github.com/atlanhq/application-sdk/commit/7731fcd))


## v3.12.0 (May 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.11.0...v3.12.0

### Features

- contracts - add standard `status` to Output base (BLDX-1244) (#1767) (by @Aryamanz29 in [187b257](https://github.com/atlanhq/application-sdk/commit/187b257))
- add --raise-prs mode to open migration PRs against consumers (#1771) (by @cmgrote in [a85acf5](https://github.com/atlanhq/application-sdk/commit/a85acf5))
- credentials - inject x-atlan-app-* headers on pyatlan clients (BLDX-1246) (#1768) (by @Aryamanz29 in [9360d8b](https://github.com/atlanhq/application-sdk/commit/9360d8b))
- strongly type all errors according to error hierarchy (#1754) (by @cmgrote in [1a3ab11](https://github.com/atlanhq/application-sdk/commit/1a3ab11))
- publish app/generated/ JSON files as app_configs to GM (#1747) (by @SanilK2108 in [9a46b54](https://github.com/atlanhq/application-sdk/commit/9a46b54))

### Bug Fixes

- resolve created_by from PR author, not triggering_actor (#1772) (by @anurag-atlan in [a44bc1e](https://github.com/atlanhq/application-sdk/commit/a44bc1e))
- send semver image tag to GM and fix branch slug for release builds (#1776) (by @cmgrote in [bf83d36](https://github.com/atlanhq/application-sdk/commit/bf83d36))
- rename release_model 'versioned' → 'semver' and include in GM publish payload (#1777) (by @cmgrote in [3ce2a62](https://github.com/atlanhq/application-sdk/commit/3ce2a62))
- break observability→storage circular import and add logger.log() (#1779) (by @cmgrote in [280aec0](https://github.com/atlanhq/application-sdk/commit/280aec0))


## v3.11.0 (May 15, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.10.0...v3.11.0

### Features

- include sdk_version in EventMetadata (#1760) (by @vaibhavatlan in [059873e](https://github.com/atlanhq/application-sdk/commit/059873e))
- add local_dev_mode for zero-install local app development (#1759) (by @vaibhavatlan in [f77e0c7](https://github.com/atlanhq/application-sdk/commit/f77e0c7))

### Bug Fixes

- tighten release_tag bypass and add release_model opt-in for versioned releases (#1757) (by @cmgrote in [14aa2e5](https://github.com/atlanhq/application-sdk/commit/14aa2e5))
- emit top-level hidden auth panes for JDBC-URL agent merge (HYP-1251) (#1761) (by @prateek11rai in [6e1a8e6](https://github.com/atlanhq/application-sdk/commit/6e1a8e6))
- fix Windows example CI and Capability Manifest Drift on release PRs (#1766) (by @cmgrote in [763785a](https://github.com/atlanhq/application-sdk/commit/763785a))


## v3.10.0 (May 14, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.9.0...v3.10.0

### Features

- migrate ParquetFileWriter uploads to FileReference for SHA-256 dedup and parallel uploads (#1691) (by @vaibhavatlan in [03fdd99](https://github.com/atlanhq/application-sdk/commit/03fdd99))
- add audit-consumers skill with major-version filter (#1733) (by @cmgrote in [1f45199](https://github.com/atlanhq/application-sdk/commit/1f45199))
- extend audit-consumers with tool.uv.sources version detection and triage (#1734) (by @cmgrote in [7750c39](https://github.com/atlanhq/application-sdk/commit/7750c39))
- sync ADR-0013 and common.md with WorkerEvictedError and cause_repr reality (#1735) (by @cmgrote in [008955e](https://github.com/atlanhq/application-sdk/commit/008955e))
- add typed-error prescription to signal-over-noise (#1736) (by @cmgrote in [8213113](https://github.com/atlanhq/application-sdk/commit/8213113))
- add SDR cross-repo trigger for connector PRs [BLDX-1254] (#1710) (by @Aryamanz29 in [ef78e62](https://github.com/atlanhq/application-sdk/commit/ef78e62))
- add ObjectStore metric exporter for OTel instruments (#1722) (by @Garavitey in [2039cff](https://github.com/atlanhq/application-sdk/commit/2039cff))
- canonical reference for connector SDR + full-DAG E2E pipelines (#1753) (by @Aryamanz29 in [9745175](https://github.com/atlanhq/application-sdk/commit/9745175))
- add set-last-sync-details primitive (BLDX-1229) (#1741) (by @vaibhavatlan in [e064c49](https://github.com/atlanhq/application-sdk/commit/e064c49))

### Bug Fixes

- stop downstream jobs cascade-skipping when validate-channel skips (#1728) (by @adityachoudhury-cloud in [b8bea1e](https://github.com/atlanhq/application-sdk/commit/b8bea1e))
- evolve signal-over-noise typed-error prescription (#1738) (by @cmgrote in [2c74752](https://github.com/atlanhq/application-sdk/commit/2c74752))
- add test assertion migration rules to typed-error prescription (#1739) (by @cmgrote in [581ff40](https://github.com/atlanhq/application-sdk/commit/581ff40))
- align preflight response shape with SageV2 widget (BLDX-901 follow-up, DBBI-665) (#1744) (by @Rittick-SRoy in [5f7ea87](https://github.com/atlanhq/application-sdk/commit/5f7ea87))
- guard prefix downloads against path-traversal keys (BLDX-1270) (#1748) (by @vaibhavatlan in [115b8ac](https://github.com/atlanhq/application-sdk/commit/115b8ac))
- re-add components-dir + compose-overlay overrides for multi-pipeline connectors (#1752) (by @Aryamanz29 in [57c69bc](https://github.com/atlanhq/application-sdk/commit/57c69bc))


## v3.9.0 (May 12, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.8.0...v3.9.0

### Features

- port signal-over-noise from awesome-ai (#1719) (by @Garavitey in [3756697](https://github.com/atlanhq/application-sdk/commit/3756697))

### Bug Fixes

- flush SegmentClient queue on SIGTERM (BLDX-1260) (#1723) (by @cmgrote in [1ff0297](https://github.com/atlanhq/application-sdk/commit/1ff0297))


## v3.8.0 (May 11, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.7.0...v3.8.0

### Features

- add SqlApp consolidated SQL template [BLDX-968] (#1589) (by @Aryamanz29 in [dd61012](https://github.com/atlanhq/application-sdk/commit/dd61012))
- flatten failure.category/audience/code onto ended logs (#1706) (by @anuj-atlan in [aecdede](https://github.com/atlanhq/application-sdk/commit/aecdede))

### Bug Fixes

- skip None values in OTEL attribute build instead of stringifying (#1697) (by @saig214 in [c3385a4](https://github.com/atlanhq/application-sdk/commit/c3385a4))
- allowlist 5 HIGH CVEs blocking publish-app security gate (py3-pip-wheel, Twisted, rustls-webpki) (#1702) (by @TechyMT in [c96bfc0](https://github.com/atlanhq/application-sdk/commit/c96bfc0))
- avoid handler metrics Temporal proxy traceback (#1705) (by @fyzanshaik-atlan in [deadd6e](https://github.com/atlanhq/application-sdk/commit/deadd6e))
- replace os.path.exists guards in JsonFileWriter with buffer-size checks to prevent silent upload skip (#1655) (by @swataswayam-14 in [e9ea907](https://github.com/atlanhq/application-sdk/commit/e9ea907))
- skip vpa.maxAllowed clamp rule when updateMode=Off (#1712) (by @anuj-atlan in [3c61a11](https://github.com/atlanhq/application-sdk/commit/3c61a11))


## v3.7.0 (May 07, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.6.1...v3.7.0

### Features

- free retry on worker eviction without burning Temporal attempts (#1681) (by @anuj-atlan in [3504c55](https://github.com/atlanhq/application-sdk/commit/3504c55))

### Bug Fixes

- run_dev_combined() honors env-var fallbacks for connection-shaped kwargs (#1614) (by @AtMrun in [2e8bb6b](https://github.com/atlanhq/application-sdk/commit/2e8bb6b))


## v3.6.1 (May 06, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.6.0...v3.6.1

### Bug Fixes

- restore secondary OTLP log exporter for S3 archival [ARUN-539] (#1684) (by @louisnow in [fa1a100](https://github.com/atlanhq/application-sdk/commit/fa1a100))


## v3.6.0 (May 06, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.5.0...v3.6.0

### Features

- handler - expose form metadata in PreflightInput (#1643) (by @chaitanyaatlan in [ef538ac](https://github.com/atlanhq/application-sdk/commit/ef538ac))
- fix documentation drift against v3 SDK (BLDX-1203) (#1632) (by @cmgrote in [49fc15f](https://github.com/atlanhq/application-sdk/commit/49fc15f))
- FileReference reliability, concurrency, observability, and ergonomics [BLDX-1155] (#1636) (by @vaibhavatlan in [f16e58d](https://github.com/atlanhq/application-sdk/commit/f16e58d))
- trend-table sort, SDK Vulns source-of-truth, header timestamp fix (#1657) (by @mananjain99 in [1fc0bc0](https://github.com/atlanhq/application-sdk/commit/1fc0bc0))
- DISTR-370 add objectstore:// branch in resolve_credential_file for **Non-sensitive files** (#1638) (by @Lalit3716-atlan in [b85bafc](https://github.com/atlanhq/application-sdk/commit/b85bafc))
- expose handler ops as SDR workflows (#1561) (by @Garavitey in [95193b4](https://github.com/atlanhq/application-sdk/commit/95193b4))
- introduce typed Pydantic bases, deprecate dict[str, Any] inputs [BLDX-1224] (#1662) (by @vaibhavatlan in [2fcb486](https://github.com/atlanhq/application-sdk/commit/2fcb486))
- consolidate to FastAPI instrumentor + 3 worker interceptors [ARUN-539] (#1573) (by @firecast in [2ccf34e](https://github.com/atlanhq/application-sdk/commit/2ccf34e))
- add SDR e2e composite action + pytest base class (#1669) (by @Lalit3716-atlan in [8af18f3](https://github.com/atlanhq/application-sdk/commit/8af18f3))
- typed AppError hierarchy with Audience routing, categorical leaves, and back-compat aliases [BLDX-1195] (#1656) (by @cmgrote in [a2cc8b7](https://github.com/atlanhq/application-sdk/commit/a2cc8b7))

### Bug Fixes

- sql - tolerant UTF-8 typecaster on psycopg cursors (#1642) (by @sachi-atlan in [bfa8e46](https://github.com/atlanhq/application-sdk/commit/bfa8e46))
- guard capability-manifest grep pipeline against pipefail (#1654) (by @cmgrote in [a609957](https://github.com/atlanhq/application-sdk/commit/a609957))
- decode OID 0 as tolerant UTF-8 for PgBouncer transaction pooling (#1652) (by @mothership-ai[bot] in [aa1079a](https://github.com/atlanhq/application-sdk/commit/aa1079a))
- split logger sinks by severity (#1666) (by @Garavitey in [8e59567](https://github.com/atlanhq/application-sdk/commit/8e59567))


## v3.5.0 (May 01, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.4.0...v3.5.0

### Features

- sql - make pool pre-ping configurable (#1591) (by @fyzanshaik-atlan in [fee1a05](https://github.com/atlanhq/application-sdk/commit/fee1a05))
- tighten upgrade-v3 idioms from atlan-mssql-app#89 review (#1630) (by @AtMrun in [f0561a3](https://github.com/atlanhq/application-sdk/commit/f0561a3))
- add capability-manifest skill and initial SDK capability manifest (#1637) (by @cmgrote in [85d1c73](https://github.com/atlanhq/application-sdk/commit/85d1c73))

### Bug Fixes

- stream CloudStore file transfers to eliminate OOM risk [BLDX-1198] (#1624) (by @cmgrote in [22dfb08](https://github.com/atlanhq/application-sdk/commit/22dfb08))
- drain delay before worker shutdown to prevent phantom task slot deadlock (#1174) (by @tczhao in [189b9ac](https://github.com/atlanhq/application-sdk/commit/189b9ac))
- address CVEs via temporalio bump and uv lock upgrade [BLDX-1212] (#1640) (by @vaibhavatlan in [6de53dc](https://github.com/atlanhq/application-sdk/commit/6de53dc))


## v3.4.0 (April 29, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.3.0...v3.4.0

### Features

- bundle of UX and accuracy improvements (#1596) (by @mananjain99 in [a71fee9](https://github.com/atlanhq/application-sdk/commit/a71fee9))
- add reusable three-stage release flow for app repos (#1597) (by @cmgrote in [6e21bf1](https://github.com/atlanhq/application-sdk/commit/6e21bf1))
- fix stale base image tags in README and docs (#1623) (by @cmgrote in [a1d6fed](https://github.com/atlanhq/application-sdk/commit/a1d6fed))

### Bug Fixes

- (sql-filters) anchor exclude/include regex to prevent substring matches (#1594) (by @sachi-atlan in [a45d458](https://github.com/atlanhq/application-sdk/commit/a45d458))
- HYP-851 handle unset OTel metric metadata (#1586) (by @fyzanshaik-atlan in [c7d9036](https://github.com/atlanhq/application-sdk/commit/c7d9036))
- strip whitespace from secret_path on load and use (#1592) (by @avinash-atlan in [5fadf7f](https://github.com/atlanhq/application-sdk/commit/5fadf7f))
- HEAD-check before single-file download in materialize_file_reference (#1612) (by @vaibhavatlan in [f1cc78c](https://github.com/atlanhq/application-sdk/commit/f1cc78c))
- replace ContextVar substrate with module-level singleton (#1615) (by @cmgrote in [e825a8f](https://github.com/atlanhq/application-sdk/commit/e825a8f))
- avoid bash errexit on empty RELEASE_TAGS in compute-image-tags (#1616) (by @chaitanyaatlan in [9dc9350](https://github.com/atlanhq/application-sdk/commit/9dc9350))
- redact secrets and PII from logs, metrics, and trace attributes (#1601) (by @vaibhavatlan in [4279250](https://github.com/atlanhq/application-sdk/commit/4279250))
- preserve internal ClientError; consistent sync/async error contract (#1602) (by @vaibhavatlan in [70766e8](https://github.com/atlanhq/application-sdk/commit/70766e8))
- workflow status reporting correctness in /get_result, /stop, /get_workflow_status (#1603) (by @vaibhavatlan in [9ae824e](https://github.com/atlanhq/application-sdk/commit/9ae824e))
- move mutable class-level defaults to instance state in BaseSQLClient and Reader (#1606) (by @vaibhavatlan in [c11b34c](https://github.com/atlanhq/application-sdk/commit/c11b34c))
- tighten broad except clauses to surface real failures (#1607) (by @vaibhavatlan in [096ef74](https://github.com/atlanhq/application-sdk/commit/096ef74))
- lifecycle and correctness fixes across handler, main, app, transformers, and traces_adaptor (#1608) (by @vaibhavatlan in [4159a19](https://github.com/atlanhq/application-sdk/commit/4159a19))
- narrow get_backfill_tables bare-except to ValueError [BLDX-1190] (#1609) (by @vaibhavatlan in [a8e95b7](https://github.com/atlanhq/application-sdk/commit/a8e95b7))
- use release_tag as GM Marketplace version when available (#1618) (by @Aryamanz29 in [633134b](https://github.com/atlanhq/application-sdk/commit/633134b))
- skip zero-byte GCS directory markers in list_keys (#1622) (by @chaitanyaatlan in [cc32958](https://github.com/atlanhq/application-sdk/commit/cc32958))


## v3.3.0 (April 27, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.2.0...v3.3.0

### Features

- add CredentialRef.resolve() — strongly typed credential routing for agent + direct modes (#1550) (by @vaibhavatlan in [9041557](https://github.com/atlanhq/application-sdk/commit/9041557))
- redirect activity_utils internals to input.workflow_id [BLDX-1149] (#1570) (by @vaibhavatlan in [67bfe46](https://github.com/atlanhq/application-sdk/commit/67bfe46))

### Bug Fixes

- export CREATED_BY so Python subprocess can read it (#1553) (by @adityachoudhury-cloud in [76b2dd6](https://github.com/atlanhq/application-sdk/commit/76b2dd6))
- type SQL filter fields as dict | str union [BLDX-1125] (#1532) (by @Aryamanz29 in [d6ed882](https://github.com/atlanhq/application-sdk/commit/d6ed882))
- allowlist CVE-2026-4786 and CVE-2026-6100 (python-3.11-base) (#1555) (by @hritika-atlan in [b2ba4ae](https://github.com/atlanhq/application-sdk/commit/b2ba4ae))
- consolidate env var config through AppConfig [BLDX-1123] (#1544) (by @Aryamanz29 in [9c2710d](https://github.com/atlanhq/application-sdk/commit/9c2710d))
- add httpx pool limits and timeout to prevent connection pool deadlock [BLDX-1153] (#1575) (by @Aryamanz29 in [8ca9c45](https://github.com/atlanhq/application-sdk/commit/8ca9c45))
- skip allowlist approval check on PR open (#1583) (by @vaibhavatlan in [ecc731f](https://github.com/atlanhq/application-sdk/commit/ecc731f))
- propagate ContextVars through run_in_thread [BLDX-1150] (#1567) (by @vaibhavatlan in [6ed15cc](https://github.com/atlanhq/application-sdk/commit/6ed15cc))
- remove parquet size double-discount (#1566) (by @fyzanshaik-atlan in [dd5f342](https://github.com/atlanhq/application-sdk/commit/dd5f342))
- logging quality audit — exc_info, %-style, noise reduction (#1572) (by @cmgrote in [c0a2b8f](https://github.com/atlanhq/application-sdk/commit/c0a2b8f))
- move inline imports to top-level + enforce via PLC0415 (#1577) (by @vaibhavatlan in [baa506f](https://github.com/atlanhq/application-sdk/commit/baa506f))


## v3.2.0 (April 23, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.1.0...v3.2.0

### Features

- revamp trends tab with snapshot cards, line chart, and sortable table (#1541) (by @mananjain99 in [b78f213](https://github.com/atlanhq/application-sdk/commit/b78f213))

### Bug Fixes

- coerce pre-parsed JSON filter values to strings [BLDX-1118] (#1531) (by @Aryamanz29 in [2e211fe](https://github.com/atlanhq/application-sdk/commit/2e211fe))
- parse JSON data in invoke_binding to prevent double-encoding (#1530) (by @vaibhavatlan in [4e6a065](https://github.com/atlanhq/application-sdk/commit/4e6a065))
- skip all deploy steps when scan artifacts expired (#1537) (by @mananjain99 in [6d23f9b](https://github.com/atlanhq/application-sdk/commit/6d23f9b))
- skip non-Python packages in auto-fix (Java, Go, Helm, Rust) (#1534) (by @mananjain99 in [be1e83d](https://github.com/atlanhq/application-sdk/commit/be1e83d))
- allowlist CVE-2023-45853 (zlib1g MiniZip — no fix available) (#1538) (by @Divyanshu-Patel in [dcc5dd4](https://github.com/atlanhq/application-sdk/commit/dcc5dd4))
- resolve broken event_bus import in token refresh (#1543) (by @SwarnadeepChatterjee in [bad5b2d](https://github.com/atlanhq/application-sdk/commit/bad5b2d))
- return HTTP 400 for failed auth instead of 200 [BLDX-1092] (#1536) (by @vaibhavatlan in [8895344](https://github.com/atlanhq/application-sdk/commit/8895344))
- tighten allowlist expiry policy — CRITICAL 15d, HIGH 30d (#1545) (by @adityachoudhury-cloud in [5bc8836](https://github.com/atlanhq/application-sdk/commit/5bc8836))
- wait for sidecar readiness before querying metadata at startup (#1535) (by @anuj-atlan in [bb5bc74](https://github.com/atlanhq/application-sdk/commit/bb5bc74))
- ParquetFileWriter data loss — unique filenames + immediate upload per sub-chunk (#1547) (by @prateek11rai in [9af8023](https://github.com/atlanhq/application-sdk/commit/9af8023))


## v3.1.0 (April 22, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.0.1...v3.1.0

### Features

- SDK version tracking + migration metrics on dashboard (#1513) (by @mananjain99 in [3158790](https://github.com/atlanhq/application-sdk/commit/3158790))
- DISTR-370 add resolve_credential_file for base64 secret support (#1514) (by @Lalit3716-atlan in [3cd7cef](https://github.com/atlanhq/application-sdk/commit/3cd7cef))
- use orjson for pub/sub serialization [BLDX-1090] (#1488) (by @vaibhavatlan in [e52f5f1](https://github.com/atlanhq/application-sdk/commit/e52f5f1))
- parallelize directory upload in transfer.upload() [BLDX-1089] (#1504) (by @vaibhavatlan in [0446357](https://github.com/atlanhq/application-sdk/commit/0446357))
- parallelize S3 prefix download [BLDX-1088] (#1503) (by @vaibhavatlan in [9693aaf](https://github.com/atlanhq/application-sdk/commit/9693aaf))

### Bug Fixes

- pass github.triggering_actor as created_by in publish payload (#1509) (by @adityachoudhury-cloud in [64f302f](https://github.com/atlanhq/application-sdk/commit/64f302f))
- warn on unknown-extra keys in Input payloads [ARUN-527] (#1515) (by @SanilK2108 in [7457f99](https://github.com/atlanhq/application-sdk/commit/7457f99))
- set connection_qualified_name on ExtractionOutput (#1512) (by @SwarnadeepChatterjee in [4ddd957](https://github.com/atlanhq/application-sdk/commit/4ddd957))
- remove internal error details from 500 response [BLDX-1081] (#1486) (by @vaibhavatlan in [e230d76](https://github.com/atlanhq/application-sdk/commit/e230d76))
- check converter existence before calling [BLDX-1084] (#1487) (by @vaibhavatlan in [463bb9a](https://github.com/atlanhq/application-sdk/commit/463bb9a))
- correct API drift in handler service and run_dev_combined examples [BLDX-1086] (#1507) (by @vaibhavatlan in [abc727c](https://github.com/atlanhq/application-sdk/commit/abc727c))
- remove legacy helm/atlan-app chart [BLDX-1116] (#1519) (by @vaibhavatlan in [7dfe00a](https://github.com/atlanhq/application-sdk/commit/7dfe00a))
- use module logger in @task cleanup methods [BLDX-1083] (#1508) (by @vaibhavatlan in [f62f07f](https://github.com/atlanhq/application-sdk/commit/f62f07f))
- ARUN-533 config/non-config SLA classification (#1516) (by @EuclidStellar in [7cffa9f](https://github.com/atlanhq/application-sdk/commit/7cffa9f))
- handle Windows path separators in object store operations [BLDX-1114] (#1522) (by @Aryamanz29 in [83d1694](https://github.com/atlanhq/application-sdk/commit/83d1694))
- tools - eliminate false positive warnings in v3 readiness check [BLDX-1115] (#1517) (by @Aryamanz29 in [4009ea8](https://github.com/atlanhq/application-sdk/commit/4009ea8))
- skip dashboard deploy when scan artifacts expired (#1523) (by @mananjain99 in [58ed0c3](https://github.com/atlanhq/application-sdk/commit/58ed0c3))
- ci - skip secret-dependent jobs on fork PRs [BLDX-1113] (#1521) (by @Aryamanz29 in [94a499f](https://github.com/atlanhq/application-sdk/commit/94a499f))
- one-time reset of trend history (remove after 2026-04-23) (#1525) (by @mananjain99 in [04da1a4](https://github.com/atlanhq/application-sdk/commit/04da1a4))
- switch default versioning behavior from AUTO_UPGRADE to PINNED (#1526) (by @anuj-atlan in [79f96f3](https://github.com/atlanhq/application-sdk/commit/79f96f3))


## v3.0.1 (April 21, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v3.0.0...v3.0.1

### Features

- fix broken link and stale tasks in getting-started (#1462) (by @AtMrun in [515ff85](https://github.com/atlanhq/application-sdk/commit/515ff85))
- ready /upgrade-v3 for full connector rollout (#1467) (by @AtMrun in [b7222d7](https://github.com/atlanhq/application-sdk/commit/b7222d7))
- add v3 readiness checklist for app owners (#1481) (by @AtMrun in [2c21ac0](https://github.com/atlanhq/application-sdk/commit/2c21ac0))

### Bug Fixes

- include release_id in event metadata (#1466) (by @anuj-atlan in [589c7ce](https://github.com/atlanhq/application-sdk/commit/589c7ce))
- auto-fix adds transitive deps to pyproject.toml (#1468) (by @mananjain99 in [9a245e7](https://github.com/atlanhq/application-sdk/commit/9a245e7))
- proper pyproject.toml insertion for transitive deps (#1469) (by @mananjain99 in [5b14016](https://github.com/atlanhq/application-sdk/commit/5b14016))
- add trailing comma before inserting new dep in pyproject.toml (#1471) (by @mananjain99 in [9ff0ae2](https://github.com/atlanhq/application-sdk/commit/9ff0ae2))
- add inline comment for transitive deps in pyproject.toml (#1472) (by @mananjain99 in [a003b89](https://github.com/atlanhq/application-sdk/commit/a003b89))
- bump pymdown-extensions to unblock mkdocs build (#1465) (by @AtMrun in [846c36e](https://github.com/atlanhq/application-sdk/commit/846c36e))
- correct source_type in dashboard — base allowlist CVEs always show as Base image (#1473) (by @mananjain99 in [0969af1](https://github.com/atlanhq/application-sdk/commit/0969af1))
- add debug logging for dashboard source_type classification (#1476) (by @mananjain99 in [b45fdce](https://github.com/atlanhq/application-sdk/commit/b45fdce))
- Snyk applications section was hardcoded to source_type=app (#1477) (by @mananjain99 in [9fb1ed6](https://github.com/atlanhq/application-sdk/commit/9fb1ed6))
- dashboard — base_image source_type wins when merging CVEs across repos (#1478) (by @mananjain99 in [0c53675](https://github.com/atlanhq/application-sdk/commit/0c53675))
- pin Dapr/Temporal install scripts and Snyk reusable workflow [BLDX-1026] (#1403) (by @vaibhavatlan in [459a677](https://github.com/atlanhq/application-sdk/commit/459a677))
- hold distributed lock until business activity completes [BLDX-1025] (#1402) (by @vaibhavatlan in [c72c152](https://github.com/atlanhq/application-sdk/commit/c72c152))
- v3-readiness pulls APP_REPO_READ_TOKEN on workflow_dispatch (#1482) (by @AtMrun in [95dc659](https://github.com/atlanhq/application-sdk/commit/95dc659))
- v3-readiness runs every check, reports all failures in one pass (#1484) (by @AtMrun in [86a64a2](https://github.com/atlanhq/application-sdk/commit/86a64a2))
- delete stale data.json from S3 dashboard (#1491) (by @mananjain99 in [d4107fb](https://github.com/atlanhq/application-sdk/commit/d4107fb))
- dashboard uses repos.json manifest instead of directory listing (#1492) (by @mananjain99 in [ef9a827](https://github.com/atlanhq/application-sdk/commit/ef9a827))
- validate base-allowlist expiry policy on PRs (#1474) (by @adityachoudhury-cloud in [1336203](https://github.com/atlanhq/application-sdk/commit/1336203))
- include Snyk results in security gate — both scanners block PRs (#1494) (by @mananjain99 in [00c5445](https://github.com/atlanhq/application-sdk/commit/00c5445))
- dashboard only updates on merge to main (#1496) (by @mananjain99 in [19f0c19](https://github.com/atlanhq/application-sdk/commit/19f0c19))
- add 6 newly disclosed base image CVEs to allowlist (#1499) (by @mananjain99 in [ac236dd](https://github.com/atlanhq/application-sdk/commit/ac236dd))
- dashboard — wrap repos column for long lists (#1501) (by @mananjain99 in [43b206b](https://github.com/atlanhq/application-sdk/commit/43b206b))
- remove GraphQL auto-resolve logic from sdk-review (#1506) (by @vaibhavatlan in [65219d2](https://github.com/atlanhq/application-sdk/commit/65219d2))
- align credential resolution with production AE flow [BLDX-1077] (#1480) (by @vaibhavatlan in [0a55371](https://github.com/atlanhq/application-sdk/commit/0a55371d2a2e14c21e8c4b8779670a6c7342052f))


## v3.0.0 (April 19, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v2.8.7...v3.0.0

### Features

- clarify external boundary zone — Pydantic is correct for events (by @cmgrote in [5c392c2](https://github.com/atlanhq/application-sdk/commit/5c392c2))
- update migration docs and tooling for Pydantic contracts (by @cmgrote in [19bf129](https://github.com/atlanhq/application-sdk/commit/19bf129))
- log Dapr component types and safe config at startup (by @cmgrote in [e2e9265](https://github.com/atlanhq/application-sdk/commit/e2e9265))
- enforce get_logger usage and document logging migration (by @cmgrote in [84c692a](https://github.com/atlanhq/application-sdk/commit/84c692a))
- add what's new in v3 guide (by @cmgrote in [00e15d5](https://github.com/atlanhq/application-sdk/commit/00e15d5))
- auto-detect Dapr storage binding type from atlan-defaults cloud key (by @cmgrote in [106913a](https://github.com/atlanhq/application-sdk/commit/106913a))
- add connector_name and category to ConnectionAttributes (by @cmgrote in [ab0a0b1](https://github.com/atlanhq/application-sdk/commit/ab0a0b1))
- add v2 env var fallbacks and align handler port default to 8000 (#1153) (by @cmgrote in [74319be](https://github.com/atlanhq/application-sdk/commit/74319be))
- make ATLAN_CONTRACT_GENERATED_DIR configurable (#1158) (by @cmgrote in [5988350](https://github.com/atlanhq/application-sdk/commit/5988350))
- add reusable publish-app workflow using atlan CLI (#1137) (by @adityachoudhury-cloud in [9c4df8b](https://github.com/atlanhq/application-sdk/commit/9c4df8b))
- add workflow_id and correlation_id to Input base class (#1166) (by @cmgrote in [5fe8227](https://github.com/atlanhq/application-sdk/commit/5fe8227))
- multi-app support — comma-separated ATLAN_APP_MODULE (#1196) (by @vaibhavatlan in [5251719](https://github.com/atlanhq/application-sdk/commit/5251719))
- add FetchViewsInput and FetchViewsOutput to sql_metadata (#1208) (by @hritika-atlan in [5ef3f5f](https://github.com/atlanhq/application-sdk/commit/5ef3f5f))
- port OutputInterceptor and fix correlation ID bridge for v3 (#1221) (by @Lalit3716-atlan in [369dc59](https://github.com/atlanhq/application-sdk/commit/369dc59))
- update migrate-v3 for handler endpoint fixes and asset-map pattern (#1237) (by @vaibhavatlan in [0f122b2](https://github.com/atlanhq/application-sdk/commit/0f122b2))
- add subdir parameter to UploadInput (#1219) (by @chaitanyaatlan in [cbbb510](https://github.com/atlanhq/application-sdk/commit/cbbb510))
- rewrite all examples for v3 architecture (#1256) (by @vaibhavatlan in [4e8b9bb](https://github.com/atlanhq/application-sdk/commit/4e8b9bb))
- rewrite concept docs for v3 architecture (#1257) (by @vaibhavatlan in [debfa69](https://github.com/atlanhq/application-sdk/commit/debfa69))
- fix all GitHub links to point to refactor-v3 branch (#1254) (by @vaibhavatlan in [fa0b575](https://github.com/atlanhq/application-sdk/commit/fa0b575))
- rewrite SQL application guide for v3 (#1255) (by @vaibhavatlan in [fcda76f](https://github.com/atlanhq/application-sdk/commit/fcda76f))
- align all docs with v3 architecture and remove v2 content (#1262) (by @vaibhavatlan in [4836c3c](https://github.com/atlanhq/application-sdk/commit/4836c3c))
- remove v2 content and align docs with v3 architecture (#1265) (by @vaibhavatlan in [cfe3fb4](https://github.com/atlanhq/application-sdk/commit/cfe3fb4))
- add contract generation and migration guide to migrate-v3 (#1277) (by @vaibhavatlan in [74e8579](https://github.com/atlanhq/application-sdk/commit/74e8579))
- BLDX-877 | Add Prometheus metrics support (#1291) (by @Aryamanz29 in [48c4062](https://github.com/atlanhq/application-sdk/commit/48c4062))
- add sdk-review skill for v3 PR review (#1236) (by @vaibhavatlan in [4e68499](https://github.com/atlanhq/application-sdk/commit/4e68499))
- unified entry point model — @entrypoint decorator, App ≠ workflow (#1304) (by @cmgrote in [51b887c](https://github.com/atlanhq/application-sdk/commit/51b887c))
- fix 6 broken code examples in migration guide and concept docs [BLDX-993] (#1317) (by @vaibhavatlan in [4273f48](https://github.com/atlanhq/application-sdk/commit/4273f48))
- v2 multi-model PR review pipeline with auto-fix loop (#1323) (by @vaibhavatlan in [37533fc](https://github.com/atlanhq/application-sdk/commit/37533fc))
- add @sdk-review challenge mode (port of #1345) (#1353) (by @vaibhavatlan in [d16b99d](https://github.com/atlanhq/application-sdk/commit/d16b99d))
- remove inline-QA job (port) (#1366) (by @vaibhavatlan in [f5e0dd9](https://github.com/atlanhq/application-sdk/commit/f5e0dd9))
- add designated-approver gate for security allowlist changes (#1383) (by @adityachoudhury-cloud in [612587d](https://github.com/atlanhq/application-sdk/commit/612587d))
- add CloudStore for external customer cloud buckets [BLDX-966] (#1381) (by @Aryamanz29 in [0835b4e](https://github.com/atlanhq/application-sdk/commit/0835b4e))
- remove ancestral merge, add deletion detection [BLDX-876] (#1328) (by @Aryamanz29 in [d6c723d](https://github.com/atlanhq/application-sdk/commit/d6c723d))
- add Prometheus metrics to Temporal client (#1396) (by @anuj-atlan in [239db2f](https://github.com/atlanhq/application-sdk/commit/239db2f))
- refresh security dashboard UI (#1428) (by @mananjain99 in [72d35b8](https://github.com/atlanhq/application-sdk/commit/72d35b8))
- add AppVitalsInterceptor for Temporal-native wor… (#1288) (by @EuclidStellar in [035e146](https://github.com/atlanhq/application-sdk/commit/035e146))
- parity test framework for regression detection (v3) (#1247) (by @tanishkhot in [b9b81e0](https://github.com/atlanhq/application-sdk/commit/b9b81e0))
- integration testing framework for v3 (#1233) (by @tanishkhot in [c2328bd](https://github.com/atlanhq/application-sdk/commit/c2328bd))
- port v2.8.2 → v3 [BLDX-1004] (#1440) (by @cmgrote in [6445271](https://github.com/atlanhq/application-sdk/commit/6445271))
- forward-port v2.8.5 → v3 [BLDX-1005] (#1445) (by @cmgrote in [7e7d02c](https://github.com/atlanhq/application-sdk/commit/7e7d02c))
- apply v2.8.5→v2.8.6 changes to v3 (BLDX-1037) (#1446) (by @cmgrote in [eadeba1](https://github.com/atlanhq/application-sdk/commit/eadeba1))
- remove InMemory abstractions — require Dapr for all modes [BLDX-874] (#1447) (by @Aryamanz29 in [8c0e1f1](https://github.com/atlanhq/application-sdk/commit/8c0e1f1))
- apply v2.8.6→v2.8.7 changes to v3 (BLDX-1038) (#1448) (by @cmgrote in [020c61e](https://github.com/atlanhq/application-sdk/commit/020c61e))
- add @entrypoint multi-workflow support and remove multi-module shim (by @cmgrote in [79b1624](https://github.com/atlanhq/application-sdk/commit/79b1624))
- fix on_complete signature, broken link, typos + add manifest-per-entrypoint docs (by @cmgrote in [7132b75](https://github.com/atlanhq/application-sdk/commit/7132b75))
- fix stale on_complete(success: bool) signature in sql guide and whats-new (by @cmgrote in [fa5d73c](https://github.com/atlanhq/application-sdk/commit/fa5d73c))
- fix stale anchor link to upgrading-objectstore-calls (by @cmgrote in [966dfe1](https://github.com/atlanhq/application-sdk/commit/966dfe1))
- complete and verify v3.0.0 feature list (by @cmgrote in [f9e4beb](https://github.com/atlanhq/application-sdk/commit/f9e4beb))
- correct v3.0.0 release date and reframe breaking changes (by @cmgrote in [3644823](https://github.com/atlanhq/application-sdk/commit/3644823))
- align all markdown with v3 clean-break state (by @cmgrote in [d1d60af](https://github.com/atlanhq/application-sdk/commit/d1d60af))
- promote refactor-v3 to main (v3.0.0) (#1457) (by @cmgrote in [61ff399](https://github.com/atlanhq/application-sdk/commit/61ff399))
- auto-fix vulnerabilities triggered by PR comment (#1324) (by @mananjain99 in [323a74d](https://github.com/atlanhq/application-sdk/commit/323a74d))

### Bug Fixes

- explicitly call model_dump() before passing EventMetadata to Temporal (by @cmgrote in [68b4568](https://github.com/atlanhq/application-sdk/commit/68b4568))
- default create_temporal_client to pydantic_data_converter (by @cmgrote in [21d7dfd](https://github.com/atlanhq/application-sdk/commit/21d7dfd))
- correct ConnectionRef.from_connection/to_connection and add tests (by @cmgrote in [14bd067](https://github.com/atlanhq/application-sdk/commit/14bd067))
- surface swallowed exceptions across SDK (by @cmgrote in [7db1a1c](https://github.com/atlanhq/application-sdk/commit/7db1a1c))
- improve event log signal, health check level, and sandbox crash (by @cmgrote in [5a1ed19](https://github.com/atlanhq/application-sdk/commit/5a1ed19))
- convert log kwargs to %-style and fix logger factories (by @cmgrote in [650bd0c](https://github.com/atlanhq/application-sdk/commit/650bd0c))
- skip store-sink flush inside Temporal workflow sandbox (by @cmgrote in [b83bb18](https://github.com/atlanhq/application-sdk/commit/b83bb18))
- update static-assets warning assertion to match %-style logging (by @cmgrote in [0690bef](https://github.com/atlanhq/application-sdk/commit/0690bef))
- set default extraEnv for writable tmp paths (by @cmgrote in [0bb66bb](https://github.com/atlanhq/application-sdk/commit/0bb66bb))
- extract reserved stdlib logging kwargs in _safe_log fallback path (by @cmgrote in [fa848a6](https://github.com/atlanhq/application-sdk/commit/fa848a6))
- resolve merge conflict and port deferred-failures logging pattern (#1150) (by @cmgrote in [00d19a9](https://github.com/atlanhq/application-sdk/commit/00d19a9))
- align default port to 8000 across all configs (#1154) (by @cmgrote in [393ddfa](https://github.com/atlanhq/application-sdk/commit/393ddfa))
- alias health/ready probes at both root and /server prefix (#1156) (by @cmgrote in [cb003ee](https://github.com/atlanhq/application-sdk/commit/cb003ee))
- add unversioned /manifest alias for Heracles/AE compatibility (#1164) (by @cmgrote in [76bd32e](https://github.com/atlanhq/application-sdk/commit/76bd32e))
- make event emission non-fatal and align task queue derivation with v2 (#1165) (by @cmgrote in [4acbbbd](https://github.com/atlanhq/application-sdk/commit/4acbbbd))
- correct import path for `get_correlation_context` (#1167) (by @Aryamanz29 in [418e31c](https://github.com/atlanhq/application-sdk/commit/418e31c))
- remove exc_info=True from BaseClient error handlers (#1175) (by @fyzanshaik-atlan in [2de7aa2](https://github.com/atlanhq/application-sdk/commit/2de7aa2))
- normalize v2 credential format before validation (#1177) (by @fyzanshaik-atlan in [abd9c60](https://github.com/atlanhq/application-sdk/commit/abd9c60))
- normalize flat top-level credentials to v3 array (#1183) (by @Aryamanz29 in [6a723fd](https://github.com/atlanhq/application-sdk/commit/6a723fd))
- preserve FileReference tier through materialize_file_reference (#1193) (by @chaitanyaatlan in [df87065](https://github.com/atlanhq/application-sdk/commit/df87065))
- /config endpoint object store fallback when statestore unavailable (#1199) (by @Aryamanz29 in [cd18a64](https://github.com/atlanhq/application-sdk/commit/cd18a64))
- set workflow_id on input_data before Temporal dispatch (#1204) (by @hamza-atlan in [d0cbe1f](https://github.com/atlanhq/application-sdk/commit/d0cbe1f))
- run_dev_combined env vars + ExtractionOutput missing entity counts (#1213) (by @hritika-atlan in [f911a28](https://github.com/atlanhq/application-sdk/commit/f911a28))
- auth endpoint returns success:true even when authentication fails  (#1220) (by @SatabrataPaul-GitAc in [c00fe43](https://github.com/atlanhq/application-sdk/commit/c00fe43))
- pass service account credentials to GCSStore (#1216) (by @chaitanyaatlan in [b130fee](https://github.com/atlanhq/application-sdk/commit/b130fee))
- stop pushing to application-sdk image from refactor-v3 (#1217) (by @fyzanshaik-atlan in [424f51f](https://github.com/atlanhq/application-sdk/commit/424f51f))
- local dev credential flow for /start endpoint (#1227) (by @prateek11rai in [8c068ba](https://github.com/atlanhq/application-sdk/commit/8c068ba))
- cast null-typed parquet columns to prevent silent data loss in daft multi-file reads (#1186) (by @AtMrun in [d08990a](https://github.com/atlanhq/application-sdk/commit/d08990a))
- prevent parallel transform_data race condition in download_files (#1225) (by @vaibhavatlan in [10085d3](https://github.com/atlanhq/application-sdk/commit/10085d3))
- legacy credential resolver passes dict instead of string (#1239) (by @prateek11rai in [a58d3b0](https://github.com/atlanhq/application-sdk/commit/a58d3b0))
- await AsyncConnection.execution_options in async run_query (#1241) (by @himanshp1656 in [6d25ca8](https://github.com/atlanhq/application-sdk/commit/6d25ca8))
- async load() + fix credential GUID passed as dict to v2 SecretStore (#1226) (by @hritika-atlan in [3e3afa7](https://github.com/atlanhq/application-sdk/commit/3e3afa7))
- BLDX-944: python 3.14 compat — replace asyncio.get_event_loop() with get_running_loop() (#1287) (by @Aryamanz29 in [93ec4b9](https://github.com/atlanhq/application-sdk/commit/93ec4b9))
- prevent SqlMetadataExtractor from registering as a Temporal workflow (#1249) (by @himanshp1656 in [ed30b6b](https://github.com/atlanhq/application-sdk/commit/ed30b6b))
- pass secret_store directly to handler — ContextVar not propagated through uvicorn (#1301) (by @sourikghosh in [2d8894a](https://github.com/atlanhq/application-sdk/commit/2d8894a))
- nest extra.* keys in credential flat dict conversion (#1306) (by @sourikghosh in [60a9caa](https://github.com/atlanhq/application-sdk/commit/60a9caa))
- use UTC-aware datetime for event timestamps [BLDX-989] (#1309) (by @vaibhavatlan in [0df3c98](https://github.com/atlanhq/application-sdk/commit/0df3c98))
- use functools.partial in run_sync to support kwargs [BLDX-987] (#1308) (by @vaibhavatlan in [e8d4c74](https://github.com/atlanhq/application-sdk/commit/e8d4c74))
- redact OAuth response body from exception messages [BLDX-991] (#1314) (by @vaibhavatlan in [561b8d2](https://github.com/atlanhq/application-sdk/commit/561b8d2))
- add missing exception chaining (from e) in 3 files [BLDX-992] (#1312) (by @vaibhavatlan in [f0d5eee](https://github.com/atlanhq/application-sdk/commit/f0d5eee))
- filter None values from connection string parameters [BLDX-988] (#1311) (by @vaibhavatlan in [6d12fd9](https://github.com/atlanhq/application-sdk/commit/6d12fd9))
- remove exception details from HTTP error responses [BLDX-990] (#1310) (by @vaibhavatlan in [73d61f3](https://github.com/atlanhq/application-sdk/commit/73d61f3))
- resolve auth failure + add instant UX feedback (#1331) (by @vaibhavatlan in [cda1d04](https://github.com/atlanhq/application-sdk/commit/cda1d04))
- hotfix — workflow rejected on refactor-v3 due to empty ${{ }} in comments (#1335) (by @vaibhavatlan in [c4d2b73](https://github.com/atlanhq/application-sdk/commit/c4d2b73))
- parse verdict from PR comment + align status-check lifecycle (#1340) (by @vaibhavatlan in [3e7f645](https://github.com/atlanhq/application-sdk/commit/3e7f645))
- context-aware approve message (port of PR #1341) (#1342) (by @vaibhavatlan in [3c630c5](https://github.com/atlanhq/application-sdk/commit/3c630c5))
- Re-review verb flows through Claude comment + ack + status (port of #1343) (#1344) (by @vaibhavatlan in [1cc97b7](https://github.com/atlanhq/application-sdk/commit/1cc97b7))
- demo-prep (port of #1351) (#1352) (by @vaibhavatlan in [7ca0ef0](https://github.com/atlanhq/application-sdk/commit/7ca0ef0))
- hotfix adversarial jq + inline-QA 404 (port of #1359) (#1360) (by @vaibhavatlan in [d7f87b9](https://github.com/atlanhq/application-sdk/commit/d7f87b9))
- correct inline-QA API endpoint (port) (#1362) (by @vaibhavatlan in [aa181e5](https://github.com/atlanhq/application-sdk/commit/aa181e5))
- inline-QA OIDC + ack-before-VPN + ~10min estimate (port) (#1364) (by @vaibhavatlan in [cbccd20](https://github.com/atlanhq/application-sdk/commit/cbccd20))
- CI-fix loop (Session C) + branch-keeping (port) (#1368) (by @vaibhavatlan in [be30876](https://github.com/atlanhq/application-sdk/commit/be30876))
- add missing top-level permissions (actions, workflows) (port) (#1370) (by @vaibhavatlan in [1fd705d](https://github.com/atlanhq/application-sdk/commit/1fd705d))
- remove invalid 'workflows' permission, use git merge fallback (port) (#1372) (by @vaibhavatlan in [150168c](https://github.com/atlanhq/application-sdk/commit/150168c))
- fix branch-update fallback (auth + 422 handling) (port) (#1374) (by @vaibhavatlan in [7651ef0](https://github.com/atlanhq/application-sdk/commit/7651ef0))
- pre-fetch PR diff before Claude session (#1379) (by @vaibhavatlan in [87ed3b8](https://github.com/atlanhq/application-sdk/commit/87ed3b8))
- pre-fetch PR diff before Claude session (#1378) (by @vaibhavatlan in [932a158](https://github.com/atlanhq/application-sdk/commit/932a158))
- fix gh api per_page param for adversarial step (#1386) (by @vaibhavatlan in [fbec133](https://github.com/atlanhq/application-sdk/commit/fbec133))
- fix gh api per_page param (port) (#1387) (by @vaibhavatlan in [055aad7](https://github.com/atlanhq/application-sdk/commit/055aad7))
- allowlist CVE-2024-35515 (sqlitedict 2.1.0 — no fix available) (#1382) (by @TechyMT in [3e2bc63](https://github.com/atlanhq/application-sdk/commit/3e2bc63))
- add missing allowedTools for review and auto-fix sessions (#1384) (by @vaibhavatlan in [e04051d](https://github.com/atlanhq/application-sdk/commit/e04051d))
- add missing allowedTools for review and auto-fix sessions (#1385) (by @vaibhavatlan in [f45659b](https://github.com/atlanhq/application-sdk/commit/f45659b))
- remove separate adversarial review comment (#1390) (by @vaibhavatlan in [e50bf3b](https://github.com/atlanhq/application-sdk/commit/e50bf3b))
- remove separate adversarial review comment (#1391) (by @vaibhavatlan in [63c0831](https://github.com/atlanhq/application-sdk/commit/63c0831))
- revert to single-session review (Agent subagents timeout on LiteLLM) (#1393) (by @vaibhavatlan in [d00a552](https://github.com/atlanhq/application-sdk/commit/d00a552))
- revert to single-session review (port) (#1394) (by @vaibhavatlan in [dfd563c](https://github.com/atlanhq/application-sdk/commit/dfd563c))
- stop bot comments from cancelling running reviews (#1397) (by @vaibhavatlan in [45d28ae](https://github.com/atlanhq/application-sdk/commit/45d28ae))
- use string params for workflow_dispatch inputs (#1399) (by @vaibhavatlan in [527920f](https://github.com/atlanhq/application-sdk/commit/527920f))
- use string params for workflow_dispatch inputs (port) (#1400) (by @vaibhavatlan in [e1da7a1](https://github.com/atlanhq/application-sdk/commit/e1da7a1))
- add --paginate to comment-fetching API calls (#1404) (by @vaibhavatlan in [74eac58](https://github.com/atlanhq/application-sdk/commit/74eac58))
- add --paginate to comment-fetching API calls (port) (#1406) (by @vaibhavatlan in [1744948](https://github.com/atlanhq/application-sdk/commit/1744948))
- add 8-min timeout to adversarial review step (#1411) (by @vaibhavatlan in [6cf3725](https://github.com/atlanhq/application-sdk/commit/6cf3725))
- add 8-min timeout to adversarial review step (port) (#1412) (by @vaibhavatlan in [5ab552f](https://github.com/atlanhq/application-sdk/commit/5ab552f))
- add missing shell tools to Session B/C allowed lists (#1415) (by @vaibhavatlan in [3674d0b](https://github.com/atlanhq/application-sdk/commit/3674d0b))
- add missing shell tools to Session B/C allowed lists (port) (#1416) (by @vaibhavatlan in [97a2f9c](https://github.com/atlanhq/application-sdk/commit/97a2f9c))
- use ORG_PAT_GITHUB to trigger CI on branch updates (#1417) (by @vaibhavatlan in [13faaee](https://github.com/atlanhq/application-sdk/commit/13faaee))
- sync with refactor-v3 + use ORG_PAT_GITHUB (#1420) (by @vaibhavatlan in [9bc621d](https://github.com/atlanhq/application-sdk/commit/9bc621d))
- use ORG_PAT_GITHUB for checkout and branch updates (#1419) (by @vaibhavatlan in [ae6e3bf](https://github.com/atlanhq/application-sdk/commit/ae6e3bf))
- use ORG_PAT_GITHUB for checkout and branch updates (#1418) (by @vaibhavatlan in [67ee4f1](https://github.com/atlanhq/application-sdk/commit/67ee4f1))
- final parity — paginate in prompts + cleanup (#1421) (by @vaibhavatlan in [6ee0c15](https://github.com/atlanhq/application-sdk/commit/6ee0c15))
- final parity — paginate in prompts + cleanup (port) (#1422) (by @vaibhavatlan in [3316fe1](https://github.com/atlanhq/application-sdk/commit/3316fe1))
- add atlan-ci to bot exclusion and approval dismissal (#1423) (by @vaibhavatlan in [a693467](https://github.com/atlanhq/application-sdk/commit/a693467))
- add atlan-ci to bot exclusion and approval dismissal (port) (#1424) (by @vaibhavatlan in [9601927](https://github.com/atlanhq/application-sdk/commit/9601927))
- allowlist Go stdlib CVE-2026-27137 and CVE-2026-33810 (#1425) (by @louisnow in [5a0788c](https://github.com/atlanhq/application-sdk/commit/5a0788c))
- use GITHUB_TOKEN for GraphQL calls in Finalize (#1429) (by @vaibhavatlan in [632ab90](https://github.com/atlanhq/application-sdk/commit/632ab90))
- use GITHUB_TOKEN for GraphQL calls in Finalize (port) (#1430) (by @vaibhavatlan in [85b429d](https://github.com/atlanhq/application-sdk/commit/85b429d))
- proper GraphQL token swap + remove adversarial (#1431) (by @vaibhavatlan in [16b374d](https://github.com/atlanhq/application-sdk/commit/16b374d))
- proper GraphQL token swap + remove adversarial (port) (#1432) (by @vaibhavatlan in [5d25cb9](https://github.com/atlanhq/application-sdk/commit/5d25cb9))
- make GraphQL auto-resolve non-fatal (#1435) (by @vaibhavatlan in [7c685d8](https://github.com/atlanhq/application-sdk/commit/7c685d8))
- make GraphQL auto-resolve non-fatal (port) (#1436) (by @vaibhavatlan in [927013f](https://github.com/atlanhq/application-sdk/commit/927013f))
- remove GraphQL auto-resolve block from Finalize (#1438) (by @vaibhavatlan in [d5a0630](https://github.com/atlanhq/application-sdk/commit/d5a0630))
- remove GraphQL auto-resolve block from Finalize (port) (#1439) (by @vaibhavatlan in [d790252](https://github.com/atlanhq/application-sdk/commit/d790252))
- remove time_ns() to prevent Temporal determinism violation (#1441) (by @cmgrote in [44c0bde](https://github.com/atlanhq/application-sdk/commit/44c0bde))
- allowlist CVE-2026-23949 (jaraco.context) and CVE-2026-24049 (wheel) (#1437) (by @anuj-atlan in [2892176](https://github.com/atlanhq/application-sdk/commit/2892176))
- port v2.8.4 changes to v3 [BLDX-1003] (#1442) (by @cmgrote in [b8633c7](https://github.com/atlanhq/application-sdk/commit/b8633c7))
- downgrade SQL logging to DEBUG + remove error details from HTTP responses [BLDX-1029] (#1401) (by @vaibhavatlan in [816a096](https://github.com/atlanhq/application-sdk/commit/816a096))
- upgrade Dapr runtime to latest patch and allowlist Next.js CVE (by @BichitraCodesAtlan in [599fe0f](https://github.com/atlanhq/application-sdk/commit/599fe0f))
- restore refactor-v3 to PR trigger branches; fix dataclass import in migration guide (by @cmgrote in [ee46f0d](https://github.com/atlanhq/application-sdk/commit/ee46f0d))
- add refactor-v3 to codeql.yaml triggers to restore Pre-commit Checks (by @cmgrote in [cf6444d](https://github.com/atlanhq/application-sdk/commit/cf6444d))
- replace removed InMemorySecretStore with MockSecretStore in test_agent.py (by @cmgrote in [e12ef50](https://github.com/atlanhq/application-sdk/commit/e12ef50))
- remove verify=False escape hatch from BaseClient.execute_http_post_request (by @cmgrote in [1a910f0](https://github.com/atlanhq/application-sdk/commit/1a910f0))
- remove call_by_name() from sdk-review dx-rules — method removed in v3 (by @cmgrote in [5c0cba3](https://github.com/atlanhq/application-sdk/commit/5c0cba3))
- mark test_output_e2e as integration and fix G004 ruff violations (by @cmgrote in [0b3ce76](https://github.com/atlanhq/application-sdk/commit/0b3ce76))
- valid JSON in approvers.json and restore esc() in dashboard (by @cmgrote in [09ca736](https://github.com/atlanhq/application-sdk/commit/09ca736))
- address review findings from v3 promotion PR (by @cmgrote in [847366d](https://github.com/atlanhq/application-sdk/commit/847366d))
- address SDK review findings from v3 promotion PR (by @cmgrote in [47cbb99](https://github.com/atlanhq/application-sdk/commit/47cbb99))
- upgrade vulnerable dependencies identified by Trivy (by @cmgrote in [56bdef9](https://github.com/atlanhq/application-sdk/commit/56bdef9))
- address remaining SDK review findings (by @cmgrote in [1788b8a](https://github.com/atlanhq/application-sdk/commit/1788b8a))
- resolve Snyk path traversal findings in handler service (by @cmgrote in [189b230](https://github.com/atlanhq/application-sdk/commit/189b230))
- address remaining review findings from v3 promotion PR (by @cmgrote in [4b5c1b8](https://github.com/atlanhq/application-sdk/commit/4b5c1b8))
- revert Dapr upgrade, keep only Next.js allowlist (by @BichitraCodesAtlan in [a936036](https://github.com/atlanhq/application-sdk/commit/a936036))
- eliminate os.unlink taint path in config save helper (by @cmgrote in [9d705f2](https://github.com/atlanhq/application-sdk/commit/9d705f2))
- apply sdk-review patch findings from refactor-v3 review (by @cmgrote in [23aebd3](https://github.com/atlanhq/application-sdk/commit/23aebd3))
- allowlist Next.js CVE (SNYK-JS-NEXT-15954202) (#1454) (by @louisnow in [dba16ee](https://github.com/atlanhq/application-sdk/commit/dba16ee))
- set DAPR_HTTP_PORT in e2e-examples workflow step (by @cmgrote in [bc211f3](https://github.com/atlanhq/application-sdk/commit/bc211f3))
- fix App class selection and template subclass registration (by @cmgrote in [ad44c62](https://github.com/atlanhq/application-sdk/commit/ad44c62))
- resolve CI failures in SQL examples and Windows runner (by @cmgrote in [4ec3c5d](https://github.com/atlanhq/application-sdk/commit/4ec3c5d))
- prevent SQL injection via filter field validation and remove temp-file upload (by @cmgrote in [ea06f1e](https://github.com/atlanhq/application-sdk/commit/ea06f1e))
- address sdk-review findings on last 7 commits (by @cmgrote in [5581459](https://github.com/atlanhq/application-sdk/commit/5581459))
- remove redundant compute_ae_output_fields and add missing tests (by @cmgrote in [3b9292e](https://github.com/atlanhq/application-sdk/commit/3b9292e))
- address sdk-review findings on last 10 commits (by @cmgrote in [816f6c3](https://github.com/atlanhq/application-sdk/commit/816f6c3))
- correct SqlQueryExtractor super() misuse in sql_miner example (by @cmgrote in [10d103f](https://github.com/atlanhq/application-sdk/commit/10d103f))
- address sdk-review re-review findings (Q-001–S-004) (by @cmgrote in [845114e](https://github.com/atlanhq/application-sdk/commit/845114e))
- address sdk-review findings N-001–N-005 (by @cmgrote in [f66080f](https://github.com/atlanhq/application-sdk/commit/f66080f))
- restore stub returns in sql_miner to fix CI Run Examples (by @cmgrote in [2d5d7a4](https://github.com/atlanhq/application-sdk/commit/2d5d7a4))
- address sdk-review findings N6-001–N6-011 (by @cmgrote in [091c173](https://github.com/atlanhq/application-sdk/commit/091c173))
- restore PR comment with scan results (#1460) (by @mananjain99 in [bcb662c](https://github.com/atlanhq/application-sdk/commit/bcb662c))
- use ORG_PAT_GITHUB for PR comment to fix 403 permission error (#1461) (by @mananjain99 in [90f3555](https://github.com/atlanhq/application-sdk/commit/90f3555))


## v3.0.0 (April 18, 2026)

Full Changelog: https://github.com/atlanhq/application-sdk/compare/v2.6.2...v3.0.0

### Breaking Changes

This is a major version bump with a clean break from v2. All v2 modules and APIs have been removed — there is no deprecation shim or compatibility layer. See the [v3 Upgrade Guide](docs/upgrade-guide-v3.md) for migration instructions and the v3 Replacements section below for the canonical v3 equivalents of each removed module.

**Storage API removals** (`application_sdk.storage`): The backward-compat aliases `delete_file` and `list_files` have been removed. Use `delete` and `list_keys` respectively. See [Upgrading ObjectStore calls](docs/upgrade-guide-v3.md#upgrading-objectstore-calls) in the upgrade guide.

**SQL filter validation** (`application_sdk.templates.contracts.sql_metadata`): `ExtractionInput` and `ExtractionTaskInput` now reject values containing a single quote (`'`) on the `exclude_filter`, `include_filter`, and `temp_table_regex` fields. A `ValidationError` is raised at workflow start if any of these fields contain a `'`. Real-world database name patterns do not require single quotes; this guards against SQL injection via filter substitution.

### Features

- **Schema-driven contracts** (`application_sdk.contracts`): `Input`/`Output` Pydantic model bases with payload-safety validation at class-definition time. Forbidden: `Any`, `bytes`, unbounded `list`/`dict`. Safe alternatives: `Annotated[list[T], MaxItems(N)]`, `FileReference`.

- **Infrastructure abstraction** (`application_sdk.infrastructure`): Protocol-based interfaces for `StateStore`, `SecretStore`, `PubSub`, `InputBinding`, `OutputBinding`, `CapacityPool`, `CredentialVault`, and `Subscription`. Dapr implementations in `_dapr/`, Redis in `_redis/`, mock implementations for testing in `application_sdk.testing` (`MockStateStore`, `MockSecretStore`, `MockPubSub`, etc.).

- **App + @task abstractions** (`application_sdk.app`): `App` ABC auto-registers as a Temporal workflow. `@task` decorator auto-registers as a Temporal activity with heartbeating, typed contracts, and configurable timeouts. `AppRegistry` and `TaskRegistry` singletons enable auto-discovery.

- **`@entrypoint` decorator** (`application_sdk.app`): Marks `App` methods as independently-triggerable execution paths. Each `@entrypoint` generates one Temporal workflow at worker startup. Multi-entry-point apps dispatch via `POST /workflows/v1/start?entrypoint=<name>`; single-entry-point apps retain backward-compatible naming. `EntryPointMetadata` carries the kebab-case name, typed input/output, and method name.

- **Built-in storage tasks** (`application_sdk.app`): `App.upload()`, `App.download()`, `App.cleanup_files()`, and `App.cleanup_storage()` are pre-registered `@task` methods on every `App`. Contracts are in `application_sdk.contracts.storage` (`UploadInput`, `DownloadInput`) and `application_sdk.contracts.cleanup` (`CleanupInput`, `CleanupOutput`, `StorageCleanupInput`, `StorageCleanupOutput`).

- **`App.on_complete()` lifecycle hook** (`application_sdk.app`): Override to run teardown logic after a workflow completes (success or failure). Replaces the v2 `CleanupInterceptor` pattern with an explicit, overridable method on the `App` class.

- **Temporal execution layer** (`application_sdk.execution`): `create_worker()` factory auto-discovers all registered `App` subclasses and their `@task` methods. Includes correlation ID propagation, lifecycle event interceptors, and temp-directory cleanup interceptors.

- **Handler framework** (`application_sdk.handler`): Typed `Handler` ABC with `test_auth`, `preflight_check`, `fetch_metadata`. Response contract types (`AuthStatus`, `PreflightStatus`, `ApiMetadataOutput`, `SqlMetadataOutput`) are exported from `application_sdk.handler`. `create_app_handler_service()` FastAPI factory replaces the untyped `HandlerInterface` + `APIServer` pattern.

- **CLI entry point** (`application_sdk.main`): `application-sdk --mode worker|handler|combined --app module:Class`. `run_dev_combined()` for local development. Auto-discovery of all `App` subclasses in a module.

- **Built-in SQL connector templates** (`application_sdk.templates`): `SqlMetadataExtractor`, `IncrementalSqlMetadataExtractor`, and `SqlQueryExtractor` replace the v2 workflow/activities split with typed contracts and single-class patterns. `IncrementalSqlMetadataExtractor` adds deletion detection: a current-state snapshot is uploaded at extraction time and diffed against the previous run to emit deleted-asset events automatically. `SqlMetadataExtractor` now ships default SQL execution: set `sql_client_class` and `fetch_*_sql` class attributes and call `super()` instead of re-implementing the fetch/query loop in every connector. `SqlQueryExtractor` follows the same pattern for query extraction; override `get_query_batches()` and `fetch_queries()` to provide connector-specific batch counting and data fetching.

- **External cloud storage** (`application_sdk.storage.cloud`): `CloudStore` provides async `download`, `upload`, `list`, and `get_bytes` against customer-provided S3, GCS, or Azure buckets, constructed via `CloudStore.from_credentials()` using the standard `csa-connectors-objectstore` credential format. Distinct from the tenant's own Dapr-backed store.

- **OAuth 2.0 token service** (`application_sdk.credentials`): `OAuthTokenService` wraps an `OAuthClientCredential` and manages the full client-credentials token lifecycle (acquire, cache, refresh before expiry), serialising concurrent requests with an `asyncio.Lock`. Replaces `application_sdk.clients.atlan_auth`.

- **Typed contract reference types** (`application_sdk.contracts.types`): `GitReference` (repo, branch, path), `ConnectionRef` (qualified name, type), and `StorageTier` (`TRANSIENT` / `RETAINED` / `PERSISTENT`) for use in `FileReference.tier`. These replace raw strings for external references in contract models; `TRANSIENT` files are cleaned up automatically after the workflow completes.

- **Credential system** (`application_sdk.credentials`): `CredentialRef` for portable credential handles, `CredentialResolver` for runtime lookup and decryption via the infrastructure's `CredentialVault`, and `CredentialTypeRegistry` for mapping auth-type strings to typed credential classes. `AtlanClientMixin` provides a ready-made async Atlan platform client (`create_async_atlan_client()`) for `App` subclasses that need to call the Atlan API.

- **Observability context APIs** (`application_sdk.observability`): `ExecutionContext` (workflow run ID, activity type, attempt, task queue, and related Temporal metadata) and `CorrelationContext` (correlation ID) are propagated automatically by the execution layer. Access via `get_execution_context()` / `set_execution_context()` and `get_correlation_context()` / `set_correlation_context()`.

- **`PublishInputMixin`** (`application_sdk.contracts.base`): Pydantic mixin for apps whose workflow output feeds the Automation Engine Publish App. Auto-derives `publish_state_prefix` and `current_state_prefix` from `connection_qualified_name`; callers only need to set `connection_qualified_name` and `transformed_data_prefix`.

### v3 Replacements

All v2 modules have been removed. Use the following v3 equivalents directly.

**Application**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.application` (`BaseApplication`) | `application_sdk.app.App` + `application_sdk.main.run_dev_combined` |
| `application_sdk.application.metadata_extraction.sql` (`BaseSQLMetadataExtractionApplication`) | `application_sdk.templates.SqlMetadataExtractor` |

**Worker**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.worker` (`Worker`) | `application_sdk.execution.create_worker` |

**Workflows**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.workflows` (`WorkflowInterface`) | `application_sdk.app.App` with `@task` |
| `application_sdk.workflows.metadata_extraction` | `application_sdk.templates.SqlMetadataExtractor` |
| `application_sdk.workflows.metadata_extraction.sql` | `application_sdk.templates.SqlMetadataExtractor` |
| `application_sdk.workflows.metadata_extraction.incremental_sql` | `application_sdk.templates.IncrementalSqlMetadataExtractor` |
| `application_sdk.workflows.query_extraction` | `application_sdk.templates.SqlQueryExtractor` |
| `application_sdk.workflows.query_extraction.sql` | `application_sdk.templates.SqlQueryExtractor` |

**Activities**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.activities` (`ActivitiesInterface`) | `application_sdk.app.App` with `@task` |
| `application_sdk.activities.common.models` (`ActivityResult`) | `application_sdk.common.models` (`TaskStatistics`, `TaskResult`) |
| `application_sdk.activities.common.utils` | `application_sdk.execution._temporal.activity_utils` |
| `application_sdk.activities.common.sql_utils` | `application_sdk.common.sql_utils` |
| `application_sdk.activities.lock_management` | `application_sdk.execution._temporal.lock_activities` |
| `application_sdk.activities.metadata_extraction.base` | `application_sdk.templates.BaseMetadataExtractor` |
| `application_sdk.activities.metadata_extraction.sql` | `application_sdk.templates.SqlMetadataExtractor` |
| `application_sdk.activities.metadata_extraction.incremental` | `application_sdk.templates.IncrementalSqlMetadataExtractor` |
| `application_sdk.activities.query_extraction.sql` | `application_sdk.templates.SqlQueryExtractor` |

**Handlers**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.handlers` (`HandlerInterface`) | `application_sdk.handler.base.Handler` |
| `application_sdk.handlers.base` | `application_sdk.handler.base.DefaultHandler` |
| `application_sdk.handlers.sql` | `application_sdk.templates` |

**Services**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.services.atlan_storage` | `application_sdk.storage` or `App.upload` / `App.download` |
| `application_sdk.services.eventstore` | `application_sdk.infrastructure.context.get_infrastructure().event_binding` |
| `application_sdk.services.objectstore` | `application_sdk.storage` or `App.upload` / `App.download` |
| `application_sdk.services.secretstore` | `application_sdk.infrastructure.secrets.SecretStore` |
| `application_sdk.services.statestore` | `application_sdk.infrastructure.state.StateStore` |

**Clients**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.clients.atlan` | `application_sdk.credentials.atlan_client` |
| `application_sdk.clients.atlan_auth` | `application_sdk.credentials.OAuthTokenService` |
| `application_sdk.clients.temporal` | `application_sdk.execution._temporal.worker` |
| `application_sdk.clients.workflow` | `application_sdk.execution._temporal.backend` |

**Interceptors**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.interceptors.models` | `application_sdk.contracts.events` |
| `application_sdk.interceptors.events` | `application_sdk.execution._temporal.interceptors.events` |
| `application_sdk.interceptors.cleanup` | `application_sdk.execution._temporal.interceptors.cleanup` |
| `application_sdk.interceptors.lock` | `application_sdk.execution._temporal.interceptors.lock` |
| `application_sdk.interceptors.correlation_context` | `application_sdk.execution._temporal.interceptors.correlation_context` |
| `application_sdk.interceptors.activity_failure_logging` | `application_sdk.execution._temporal.interceptors.activity_failure_logging` |
| `application_sdk.execution._temporal.interceptors.CleanupInterceptor` | `App.on_complete()` lifecycle hook |

**Test utilities**

| Removed (v2) | Use instead (v3) |
|---|---|
| `application_sdk.test_utils` | `application_sdk.testing` |
| `application_sdk.test_utils.scale_data_generator` | `application_sdk.testing.scale_data_generator` |
| `application_sdk.test_utils.credentials` | `application_sdk.testing.MockCredentialStore` |
