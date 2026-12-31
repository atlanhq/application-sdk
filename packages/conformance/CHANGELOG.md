# Changelog

All notable changes to `atlan-application-sdk-conformance` are documented here.

## [0.71.0] - 2026-12-31

### Features

- ship CloudStore in the api distribution's cloudstore extra [CONNECT-5059] (#5855) ([4b67946](https://github.com/atlanhq/application-sdk/commit/4b67946))

### Bug fixes

- K004 no longer requires files the toolkit never generates [FND-6536] [FND-6607] (#5835) ([69cd2e4](https://github.com/atlanhq/application-sdk/commit/69cd2e4))
- stop reporting vendored source, SDK-free packages and four compliant shapes [FND-6607] (#5860) ([02c512c](https://github.com/atlanhq/application-sdk/commit/02c512c))

## [0.70.0] - 2026-12-29

### Features

- flag ignored response errors and unwired fetch failures (E024, P076, FP01) (#5830) ([7dc6ecd](https://github.com/atlanhq/application-sdk/commit/7dc6ecd))

### Bug fixes

- E004 false positive on compliant code (1 repo) (#5816) ([de049e4](https://github.com/atlanhq/application-sdk/commit/de049e4))

### Other changes

- chore(deps): update dependency pyatlan to >=11.12.0,<12 (#5823) ([79e3045](https://github.com/atlanhq/application-sdk/commit/79e3045))

## [0.69.0] - 2026-12-22

### Features

- block on orjson in an app's uv.lock [FND-6481] (#5807) ([8eef6e4](https://github.com/atlanhq/application-sdk/commit/8eef6e4))
- promote O007, O008 and D019 to BLOCK [FND-6481] (#5806) ([9884786](https://github.com/atlanhq/application-sdk/commit/9884786))

### Bug fixes

- remove the six deprecated workflow inputs due in v3.68.0 [FND-6156] (#5810) ([ed8b123](https://github.com/atlanhq/application-sdk/commit/ed8b123))
- L006 false positive on compliant code (1 repo) (#5804) ([610fb72](https://github.com/atlanhq/application-sdk/commit/610fb72))
- count a sealed agent_json spec as populated [FND-6543] (#5766) ([9554b4f](https://github.com/atlanhq/application-sdk/commit/9554b4f))

### Other changes

- refactor(json): remove the deprecated orjson hooks and drop orjson from the SDK [FND-6527] (#5805) ([88ef945](https://github.com/atlanhq/application-sdk/commit/88ef945))

## [0.68.0] - 2026-12-18

### Features

- deprecate the orjson SQL hooks in favour of raw_record_bytes [FND-6483] (#5740) ([161124c](https://github.com/atlanhq/application-sdk/commit/161124c))
- seal SDR agent_json for the worker that opens it (#5701) ([abfe62a](https://github.com/atlanhq/application-sdk/commit/abfe62a))
- add list_folders, a one-level listing of the folder names under a prefix [SYSAPPS-1314] (#5733) ([60636d6](https://github.com/atlanhq/application-sdk/commit/60636d6))
- P075 flags SDR forms that hide test auth, preflight and metadata trees in agent mode (#5707) ([e2e814b](https://github.com/atlanhq/application-sdk/commit/e2e814b))
- emit a bundle entrypoint's _input.py to an importable directory [FND-6454] (#5703) ([b720ee7](https://github.com/atlanhq/application-sdk/commit/b720ee7))
- runtime = "handler" declares an HTTP-only app; K004 keys on it [FND-6353] (#5702) ([e215209](https://github.com/atlanhq/application-sdk/commit/e215209))
- ADR-0026 exempts PopularityWorkflow, renames lineage's card step, and treats bridge's partner extracts as apps of their own [FND-6379] (#5690) ([07815e0](https://github.com/atlanhq/application-sdk/commit/07815e0))
- P074 blocks any app name not derived from the marketplace name [FND-6324] (#5680) ([27828ff](https://github.com/atlanhq/application-sdk/commit/27828ff))
- add C005 IsortAlongsideRuff (BLOCK) to keep isort out of app repos [FND-6344] (#5666) ([eeccb40](https://github.com/atlanhq/application-sdk/commit/eeccb40))

### Bug fixes

- L022 false positive on compliant code (1 repo) (#5700) ([77f302a](https://github.com/atlanhq/application-sdk/commit/77f302a))
- enable the 33 chosen RUF rules in application-sdk and conformance [FND-4194] (#5694) ([e615dd0](https://github.com/atlanhq/application-sdk/commit/e615dd0))
- give every zip() an explicit strict= and keep Pkl code lines aligned after a form feed in a string [FND-4184] (#5685) ([bc86b61](https://github.com/atlanhq/application-sdk/commit/bc86b61))
- L006 false positive on compliant code (1 repo) (#5667) ([70f145c](https://github.com/atlanhq/application-sdk/commit/70f145c))
- correct T005's fix guidance (1 repo) (#5663) ([14e1dac](https://github.com/atlanhq/application-sdk/commit/14e1dac))

### Other changes

- refactor(json): migrate SDK and conformance to msgspec.json [FND-6467] (#5717) ([7fe6c24](https://github.com/atlanhq/application-sdk/commit/7fe6c24))
- chore(contract-toolkit): release v1.2.0 (#5705) ([7c548c6](https://github.com/atlanhq/application-sdk/commit/7c548c6))
- chore(lint): clear the in-scope RUF findings (stale noqa, and/or precedence, raises patterns) [FND-4189] (#5689) ([ac61705](https://github.com/atlanhq/application-sdk/commit/ac61705))
- chore(lint): enable ruff bugbear (B) rules in application-sdk and the conformance package [FND-4191] (#5688) ([f111812](https://github.com/atlanhq/application-sdk/commit/f111812))

## [0.67.0] - 2026-12-11

### Features

- record fetch-failure scope and mark incomplete files [FND-6231] (#5598) ([006457a](https://github.com/atlanhq/application-sdk/commit/006457a))
- give preflight handlers one way to signal a transient, and have F008 flag a transient returned as a NOT_READY verdict [FND-4112] (#5607) ([931483a](https://github.com/atlanhq/application-sdk/commit/931483a))
- F019 clears each value-level gap on the F016 scenarios it needs, not the whole matrix [FND-4108] (#5604) ([24c1b5e](https://github.com/atlanhq/application-sdk/commit/24c1b5e))
- F016 owes each preflight scenario once per distinct input contract, not per @entrypoint [FND-4107] (#5602) ([3df5a31](https://github.com/atlanhq/application-sdk/commit/3df5a31))
- F016 stops asking apps for the preflight scenarios the SDK proves [FND-4106] (#5600) ([5ab69f5](https://github.com/atlanhq/application-sdk/commit/5ab69f5))
- give run_in_thread a caller deadline so F011 has an SDK-native fix [FND-4109] (#5583) ([6c080be](https://github.com/atlanhq/application-sdk/commit/6c080be))
- add AEClient.scan_workflow_slugs and deprecate list_workflow_slugs, which no longer returns a cut-off listing as complete [FND-6187] (#5575) ([665907a](https://github.com/atlanhq/application-sdk/commit/665907a))
- run HTTP /check and SDR test-connection on the shared preflight runner [FND-4114] (#5564) ([dd33708](https://github.com/atlanhq/application-sdk/commit/dd33708))
- surface plugins for the runner, with one storage rule, one credential source per surface and per-call app identity [FND-4116] (#5540) ([df6392d](https://github.com/atlanhq/application-sdk/commit/df6392d))
- run the Temporal gate's handler call through one shared preflight runner [FND-4113] (#5529) ([8f2dfdb](https://github.com/atlanhq/application-sdk/commit/8f2dfdb))
- K035 blocks a toolkit below 1.0.0; retarget K001/K002 at the removed modules [FND-5567] (#5478) ([80d8937](https://github.com/atlanhq/application-sdk/commit/80d8937))

### Bug fixes

- L022 false positive on compliant code (1 repo) (#5636) ([f2f1e42](https://github.com/atlanhq/application-sdk/commit/f2f1e42))
- keep the PR author's dismiss and refuse only their waive, which also clears an incomplete review, and make the Release Gate message say so [FND-6150] (#5629) ([c7cd103](https://github.com/atlanhq/application-sdk/commit/c7cd103))
- share K006's class-registry pass and five other copied check helpers, and fail on the next cloned function body [FND-6177] (#5628) ([1695f09](https://github.com/atlanhq/application-sdk/commit/1695f09))
- fail when the byte-equality guard between bootstrap's vendored scripts and this repo's copies is removed or narrowed [FND-6175] (#5625) ([9d6219d](https://github.com/atlanhq/application-sdk/commit/9d6219d))
- keep a bounded sample of asset-model failures, so a drift that fails every record no longer holds and pickles each failure twice [FND-6146] (#5617) ([23b6a2a](https://github.com/atlanhq/application-sdk/commit/23b6a2a))
- classify a secret-store access denial as PERMISSION and the SDR storage preflight as PRECONDITION [FND-6136] (#5582) ([5618a80](https://github.com/atlanhq/application-sdk/commit/5618a80))
- match B001 method calls only on the owner class's receivers, deprecate StateStore.list_keys [FND-6220] (#5578) ([1688875](https://github.com/atlanhq/application-sdk/commit/1688875))

### Other changes

- chore(tests): pin L010 on credential attribute arguments [FND-6182] (#5555) ([9637994](https://github.com/atlanhq/application-sdk/commit/9637994))
- chore(tests): cover second spellings in K029, T014 and T018 readers [FND-6183] (#5554) ([477b2ac](https://github.com/atlanhq/application-sdk/commit/477b2ac))
- chore(tests): pin P024 against sync AtlanClient from pyatlan_v9 [FND-6180] (#5556) ([b2a4c5f](https://github.com/atlanhq/application-sdk/commit/b2a4c5f))
- chore(tests): pin every P021 exact-match I/O call and P023's time.sleep [FND-6181] (#5557) ([d1602d1](https://github.com/atlanhq/application-sdk/commit/d1602d1))
- chore(tests): pin C003 required .gitignore entries independently of the check [FND-6179] (#5553) ([29e5898](https://github.com/atlanhq/application-sdk/commit/29e5898))
- chore(conformance): teach the Renovate layering model matchCurrentVersion [FND-5568] (#5510) ([17d4788](https://github.com/atlanhq/application-sdk/commit/17d4788))

## [0.66.0] - 2026-12-09

### Features

- make K001 and K002 blocking — a legacy contract base fails the PR that adds it [FND-5561] (#5457) ([22d9204](https://github.com/atlanhq/application-sdk/commit/22d9204))
- declare every preflight setting in one App.preflight_posture [FND-4123] (#5473) ([be7dead](https://github.com/atlanhq/application-sdk/commit/be7dead))
- catch a hard gate that can never block on a NOT_READY's category [FND-4121] (#5465) ([c53675a](https://github.com/atlanhq/application-sdk/commit/c53675a))
- JoeStar catalog seam — block P071/P072/P073 (#5385) ([71a1d7e](https://github.com/atlanhq/application-sdk/commit/71a1d7e))
- make K034 blocking — a main-worker keda/vpa override fails the PR that adds it [FND-6005] (#5442) ([606070e](https://github.com/atlanhq/application-sdk/commit/606070e))

### Bug fixes

- correct E009's fix guidance (1 repo) (#5480) ([adeb52e](https://github.com/atlanhq/application-sdk/commit/adeb52e))
- O001 skips post-generate hooks directly in contract/ (#5454) ([f4ac21a](https://github.com/atlanhq/application-sdk/commit/f4ac21a))
- K001/K002 detect every way a contract reaches a legacy module [FND-5546] (#5204) ([b827230](https://github.com/atlanhq/application-sdk/commit/b827230))

### Other changes

- chore(conformance): derive K003 broad-pin major from the toolkit baseline (#5494) ([609ad19](https://github.com/atlanhq/application-sdk/commit/609ad19))
- refactor(preflight): remove the four unused 3.40.0 gate aliases and F015's env-var half [FND-4111] (#5470) ([a99fcd1](https://github.com/atlanhq/application-sdk/commit/a99fcd1))
- test(preflight): pin F015's symbol list and the gate's restated categories to the SDK [FND-4099] (#5467) ([44fe477](https://github.com/atlanhq/application-sdk/commit/44fe477))
- refactor(preflight): deprecate the _preflight_outcome re-exports in preflight_gate [FND-4122] (#5455) ([75e85ba](https://github.com/atlanhq/application-sdk/commit/75e85ba))
- chore(contract-toolkit): release v0.41.0 (#5451) ([3a31741](https://github.com/atlanhq/application-sdk/commit/3a31741))

## [0.65.1] - 2026-12-05

### Bug fixes

- make check_migration fail on every module B009 records as removed [FND-5731] (#5410) ([d881012](https://github.com/atlanhq/application-sdk/commit/d881012))
- trust a gate-check status only from the fleet App, not github-actions[bot] [FND-5707] (#5403) ([ef4c9e6](https://github.com/atlanhq/application-sdk/commit/ef4c9e6))
- jitter the not-found re-read ladder and widen P060 to value retries [FND-5718] (#5399) ([a31acf5](https://github.com/atlanhq/application-sdk/commit/a31acf5))

### Other changes

- chore(conformance): pin how far an ignore directive reaches [FND-5750] (#5407) ([95744af](https://github.com/atlanhq/application-sdk/commit/95744af))
- chore(conformance): fail when I001 accepts a non-digest suffix or C001 stops scanning composite actions [FND-5752] (#5408) ([0736b85](https://github.com/atlanhq/application-sdk/commit/0736b85))

## [0.65.0] - 2026-12-04

### Features

- one ObjectMeta record for every storage metadata result [FND-5634] (#5375) ([0f1e317](https://github.com/atlanhq/application-sdk/commit/0f1e317))
- flag a get_bytes / get_json result written to a local file (P070) [FND-5865] (#5372) ([f7516e7](https://github.com/atlanhq/application-sdk/commit/f7516e7))
- add public get_bytes and get_json small-object readers [FND-5633] (#5370) ([d7f1f17](https://github.com/atlanhq/application-sdk/commit/d7f1f17))
- find other published workflows of an app on a connection (#5359) ([8cada59](https://github.com/atlanhq/application-sdk/commit/8cada59))

### Bug fixes

- drop the ignored agent_name_override from the tests.yaml template and fail on unread reusable inputs [FND-5743] (#5349) ([fa1c061](https://github.com/atlanhq/application-sdk/commit/fa1c061))
- check SDK canonical-reference claims on PRs that change application_sdk [FND-5721] (#5345) ([e00ae9b](https://github.com/atlanhq/application-sdk/commit/e00ae9b))

### Other changes

- chore(tests): split test_catalog.py and run the module-size guard on every PR [FND-5877] (#5376) ([25e04e3](https://github.com/atlanhq/application-sdk/commit/25e04e3))

## [0.64.0] - 2026-12-02

### Features

- flag credentials passed between tasks (S003) [PARTCON-246] (#5333) ([117667b](https://github.com/atlanhq/application-sdk/commit/117667b))

### Bug fixes

- Release Gate checks out the shared review engine package beside connector_reviewer [FND-5640] (#5334) ([32bb78c](https://github.com/atlanhq/application-sdk/commit/32bb78c))
- run the shared-tree mutation test over a small fixture and time out a hung suite test [FND-5666] (#5318) ([5f4cd24](https://github.com/atlanhq/application-sdk/commit/5f4cd24))
- point E008's canonical reference at a real logged ImportError fallback [FND-5701] (#5301) ([cbe56c7](https://github.com/atlanhq/application-sdk/commit/cbe56c7))
- only a review run carries the one-review lock's run name, and the lock reads every active run [FND-5649] (#5289) ([431f3cf](https://github.com/atlanhq/application-sdk/commit/431f3cf))
- an SDR secret-store access denial is the customer's config failure, not a retryable outage (#5279) ([03b46f4](https://github.com/atlanhq/application-sdk/commit/03b46f4))
- read Pkl `name = new { … }` blocks in K031/K032/K033 [FND-5645] (#5280) ([0aeefb3](https://github.com/atlanhq/application-sdk/commit/0aeefb3))

### Other changes

- chore: hold every test root to the 1,500-line and wall-clock guards, and split the two reviewer test modules by area [FND-5651] (#5302) ([ade41bc](https://github.com/atlanhq/application-sdk/commit/ade41bc))

## [0.63.0] - 2026-12-01

### Features

- add K034 — flag main-worker keda/vpa overrides of the platform defaults [FND-3541] (#5228) ([fc8067f](https://github.com/atlanhq/application-sdk/commit/fc8067f))
- flag imports inside workflow code (P069) [FND-5533] (#5165) ([aec24a7](https://github.com/atlanhq/application-sdk/commit/aec24a7))

### Bug fixes

- deprecate the clients.ssl_utils and storage._obstore_config shims [FND-5239] (#5262) ([0d54b9f](https://github.com/atlanhq/application-sdk/commit/0d54b9f))
- retire the per-repo mothership, Claude and Codex PR reviewers via bootstrap [FND-5614] (#5250) ([1c81e5b](https://github.com/atlanhq/application-sdk/commit/1c81e5b))
- check nested models for payload safety, and fail an oversized task result without retrying [FND-5457] (#5224) ([8064005](https://github.com/atlanhq/application-sdk/commit/8064005))
- cap requires-python below 3.15 and report next-Python install blockers [FND-5476] (#5195) ([d20cd39](https://github.com/atlanhq/application-sdk/commit/d20cd39))
- enable ruff B017 and PT011 and make every broad pytest.raises name the failure it expects [FND-5483] (#5187) ([c28df92](https://github.com/atlanhq/application-sdk/commit/c28df92))
- rename the colliding testing.Handler and template Upload contracts, deprecate ExecutionSettings' unread Temporal fields, mark deprecated names in the capability manifest [FND-4095] (#5180) ([41dc11c](https://github.com/atlanhq/application-sdk/commit/41dc11c))
- give DAPR_COMPONENTS_PATH, ATLAN_DEPLOYMENT_NAME and the pod name one reader and one default each [FND-4265] (#5175) ([a9ed95d](https://github.com/atlanhq/application-sdk/commit/a9ed95d))
- drop unread freshness frontmatter and fix add-mcp-tool's tool-list check [FND-5247] (#5151) ([a54ecec](https://github.com/atlanhq/application-sdk/commit/a54ecec))
- record a def whose first statement warns DeprecationWarning in the deprecation manifest [FND-4269] (#5152) ([4ecd5eb](https://github.com/atlanhq/application-sdk/commit/4ecd5eb))
- remove the signal-over-noise skill, move typed-error-prescription.md into typed-failures [FND-5245] (#5150) ([f9cbe2d](https://github.com/atlanhq/application-sdk/commit/f9cbe2d))

### Other changes

- chore(contract-toolkit): release v0.40.0 (#5172) ([8dd2d9d](https://github.com/atlanhq/application-sdk/commit/8dd2d9d))
- chore(lint): give each BaseClient its own default dicts, and enable ruff UP and B006 [FND-5249] (#5273) ([7965ebd](https://github.com/atlanhq/application-sdk/commit/7965ebd))
- refactor(structure): collapse duplicated helpers into one in-workflow check, one workflow-id reader, one signature validator and one reader body [FND-4264] (#5214) ([537b228](https://github.com/atlanhq/application-sdk/commit/537b228))
- refactor(structure): move workflow generation and storage task bodies out of app/base.py and break the app/execution import cycle [FND-4263] (#5201) ([5b219e2](https://github.com/atlanhq/application-sdk/commit/5b219e2))
- chore(tests): pin the asyncio fixture loop scope and fail SDK-attributed DeprecationWarnings [FND-5474] (#5194) ([789de8b](https://github.com/atlanhq/application-sdk/commit/789de8b))
- refactor: delete the state_store= parameter and the interceptor build-constant aliases past their removal version [FND-4094] (#5178) ([46f6560](https://github.com/atlanhq/application-sdk/commit/46f6560))
- refactor: declare __all__ on every public module so imported names stop pinning the symbol-removal gate [FND-4259] (#5174) ([19243b0](https://github.com/atlanhq/application-sdk/commit/19243b0))

## [0.62.0] - 2026-11-26

### Features

- E023 flags consumption of the deprecated AAF error_code surface [FND-389] (#5143) ([7d73cc9](https://github.com/atlanhq/application-sdk/commit/7d73cc9))
- one byte-put primitive, CloudStore delegates to batch [FND-4684] (#5137) ([d0c2ee6](https://github.com/atlanhq/application-sdk/commit/d0c2ee6))
- rebuild a typed AppError from FailureDetails outside SqlApp [FND-4687] (#5135) ([524129b](https://github.com/atlanhq/application-sdk/commit/524129b))
- lift connector credential-form fields as credential keys on every surface, deprecate patching service globals, and add B010 for SDK rebinds [FND-4688] (#5132) ([da0aba3](https://github.com/atlanhq/application-sdk/commit/da0aba3))
- one settings type per cloud for every obstore store builder [FND-4681] (#5131) ([db40405](https://github.com/atlanhq/application-sdk/commit/db40405))
- make extract_entity, transform_entity and resolve_output_path public [FND-4686] (#5129) ([430929d](https://github.com/atlanhq/application-sdk/commit/430929d))
- Release Gate requires the connector-reviewer verdict and runs from application-sdk [FND-5321] (#5099) ([dc44fc9](https://github.com/atlanhq/application-sdk/commit/dc44fc9))
- add K032/K033 — check @task(pool=) against the deployed worker pools [FND-5230] (#5089) ([e46365c](https://github.com/atlanhq/application-sdk/commit/e46365c))
- add K031 PinnedWorkerTaskQueue — flag a hard-coded ATLAN_TASK_QUEUE (#5077) ([3e23c56](https://github.com/atlanhq/application-sdk/commit/3e23c56))

### Bug fixes

- agents validate with unit and integration tests, never e2e [FND-5511] (#5148) ([bf6e3e6](https://github.com/atlanhq/application-sdk/commit/bf6e3e6))
- make the package a uv workspace member and drop its second lock [FND-4671] (#5141) ([0bc743b](https://github.com/atlanhq/application-sdk/commit/0bc743b))
- retire the marketplace Playwright e2e shims and update-deps.yml via bootstrap [FND-5500] (#5144) ([232e1fd](https://github.com/atlanhq/application-sdk/commit/232e1fd))
- grade a slashed qualified name on its ancestors' boundaries (FND-5435) (#5122) ([76fedbb](https://github.com/atlanhq/application-sdk/commit/76fedbb))
- one canonical type form for every backwards-compat checker [FND-4685] (#5130) ([eed35a6](https://github.com/atlanhq/application-sdk/commit/eed35a6))
- retire the per-repo dep-cooldown workflow via bootstrap (#5114) ([5b7c244](https://github.com/atlanhq/application-sdk/commit/5b7c244))
- delete migrate-to-native, fix a dead link, symlink duplicated skills, test skill paths [FND-4697] (#5108) ([acddc4a](https://github.com/atlanhq/application-sdk/commit/acddc4a))
- O001 false positive on compliant code (1 repo) (#5100) ([c4f34e5](https://github.com/atlanhq/application-sdk/commit/c4f34e5))
- L022 false positive on compliant code (1 repo) (#5080) ([8a6bb50](https://github.com/atlanhq/application-sdk/commit/8a6bb50))
- mark K031 a migration rule, align ATLAN_TASK_QUEUE docs, share pkl/yaml helpers [FND-5403] (#5086) ([c9397a7](https://github.com/atlanhq/application-sdk/commit/c9397a7))

### Other changes

- refactor(release): one release train for conformance and contract-toolkit, __version__ from package metadata [FND-4672] (#5146) ([dc4c5f7](https://github.com/atlanhq/application-sdk/commit/dc4c5f7))
- chore(tests): parametrise repeated-scaffold test clusters [FND-4943] (#5117) ([f0dffd6](https://github.com/atlanhq/application-sdk/commit/f0dffd6))

## [0.61.0] - 2026-11-24

### Features

- a principle's applies-to can name path globs [FND-5316] (#5069) ([85968b8](https://github.com/atlanhq/application-sdk/commit/85968b8))
- make P004 DirectTemporalImport a blocking rule [FND-5383] (#5065) ([059e52a](https://github.com/atlanhq/application-sdk/commit/059e52a))
- give apps a workflow-safe per-run scratch dir and flag tempfile in app code [FND-5364] (#5057) ([bbfd627](https://github.com/atlanhq/application-sdk/commit/bbfd627))
- bootstrap removes the mothership review rule sets and the app's local rules folder [FND-5317] (#5016) ([185b375](https://github.com/atlanhq/application-sdk/commit/185b375))
- bootstrap installs the connector reviewer and retires the mothership review kit [FND-5317] (#5022) ([aa41d88](https://github.com/atlanhq/application-sdk/commit/aa41d88))

### Bug fixes

- a shorter CLAUDE.md block, and suppression only for a genuine exception [FND-5317] (#5063) ([6f838b2](https://github.com/atlanhq/application-sdk/commit/6f838b2))
- E016 accepts a group member re-raised through a local (#5033) ([a5ce98c](https://github.com/atlanhq/application-sdk/commit/a5ce98c))
- L022 false positive on compliant code (1 repo) (#5027) ([d910459](https://github.com/atlanhq/application-sdk/commit/d910459))

## [0.60.0] - 2026-11-17

### Features

- grade a pull request on the blocking findings it introduces [FND-5029] (#4947) ([082384b](https://github.com/atlanhq/application-sdk/commit/082384b))
- Release Gate refuses a release PR pinned to an unreleased SDK [FND-5027] (#4939) ([b4303f0](https://github.com/atlanhq/application-sdk/commit/b4303f0))

### Bug fixes

- derive every rule's help link from its id, pinned to the release tag [FND-4662] (#4959) ([34f2212](https://github.com/atlanhq/application-sdk/commit/34f2212))
- verify canonical_reference paths and symbols against the reference apps nightly [FND-4665] (#4953) ([3628478](https://github.com/atlanhq/application-sdk/commit/3628478))
- fold duplicated scan_path, SDR-app and SDK-alias helpers into _ast_common [FND-4669] (#4949) ([deef6d4](https://github.com/atlanhq/application-sdk/commit/deef6d4))
- split silent_swallow and dependency_conformance by rule, ratchet C901/PLR0915 [FND-4668] (#4948) ([686ea76](https://github.com/atlanhq/application-sdk/commit/686ea76))
- align the ruff config with the root's rule set [FND-4670] (#4944) ([affeb51](https://github.com/atlanhq/application-sdk/commit/affeb51))
- register checks from a module tuple, scan checkouts under excluded-name dirs, default rule mechanism to static [FND-4945] (#4936) ([9480e2c](https://github.com/atlanhq/application-sdk/commit/9480e2c))

### Other changes

- chore(testing): deprecate orphaned Hypothesis strategies, merge the SQL duplicate, bound every integer [FND-4292] (#4958) ([01c2817](https://github.com/atlanhq/application-sdk/commit/01c2817))

## [0.59.0] - 2026-11-17

### Features

- P066 flags httpx transports built without proxy= (#4932) ([e26a8aa](https://github.com/atlanhq/application-sdk/commit/e26a8aa))
- assert a kit run's output against declared schemas with value rules, replacing validate_with_pandera [FND-5007] (#4905) ([5e0338d](https://github.com/atlanhq/application-sdk/commit/5e0338d))

### Bug fixes

- read YAML comments one way in every check and share the duplicated helpers [FND-4946] (#4930) ([1c308ce](https://github.com/atlanhq/application-sdk/commit/1c308ce))
- stop shipping an unused npm project in the wheel and drop its Renovate lock bound [FND-4666] (#4923) ([188d10d](https://github.com/atlanhq/application-sdk/commit/188d10d))
- generate the SDK contract-field registries from SDK source instead of hand-mirroring them [FND-4947] (#4927) ([35bc7d1](https://github.com/atlanhq/application-sdk/commit/35bc7d1))
- report a file that fails to parse instead of reading it as clean [FND-4664] (#4924) ([aa70cfb](https://github.com/atlanhq/application-sdk/commit/aa70cfb))
- update ruff to v0.17.5 (#4913) ([1fa3a61](https://github.com/atlanhq/application-sdk/commit/1fa3a61))
- read the CPU limit in get_actual_cpu_count, and deprecate file_converter, the Redshift helpers, get_safe_num_threads, TaskResult and the v2 event-registration models for v4.0 [FND-4914] (#4906) ([e643594](https://github.com/atlanhq/application-sdk/commit/e643594))
- raise non-deprecated leaves instead of the ten error classes due for v4.0 removal [FND-4910] (#4902) ([f461f45](https://github.com/atlanhq/application-sdk/commit/f461f45))

### Other changes

- refactor(testing): deprecate the 46 names that exist only to serve BaseIntegrationTest, pointing the pandera validators and IntegrationTestClient at their replacements [FND-4911] (#4909) ([a6a6a08](https://github.com/atlanhq/application-sdk/commit/a6a6a08))
- refactor(testing): import the AE DAG types from harness.automation_engine, not the deprecated e2e.client, and point the full_dag notices there [FND-4912] (#4900) ([b7b01bd](https://github.com/atlanhq/application-sdk/commit/b7b01bd))

## [0.58.0] - 2026-11-13

### Features

- serve the API host's config and file routes through obstore on S3, GCS and Azure Blob [FND-4964] (#4877) ([6fbed63](https://github.com/atlanhq/application-sdk/commit/6fbed63))
- opt-in LFS checkout and Java setup for the Unit and Integration jobs [FND-4970] (#4884) ([a3bc6a3](https://github.com/atlanhq/application-sdk/commit/a3bc6a3))

### Bug fixes

- route every caller apt package list through one validating script [FND-4908] (#4889) ([b0685b7](https://github.com/atlanhq/application-sdk/commit/b0685b7))
- keep build-and-publish.yaml's certify apt_packages across a resync [FND-4968] (#4883) ([43807f1](https://github.com/atlanhq/application-sdk/commit/43807f1))
- migrate-asset-modeling built on principles; P052 envelope and P028 input rules [FND-4859] (#4811) ([512dc78](https://github.com/atlanhq/application-sdk/commit/512dc78))
- route ObjectStoreMetricExporter through the shared observability writer [FND-4895] (#4871) ([fa5a9d1](https://github.com/atlanhq/application-sdk/commit/fa5a9d1))
- deprecate needs_lock, which has no effect in v3, and the Redis clients [FND-4888] (#4863) ([8261491](https://github.com/atlanhq/application-sdk/commit/8261491))
- remove the retention sweep that never deleted from the object store [FND-4889] (#4868) ([dde70f8](https://github.com/atlanhq/application-sdk/commit/dde70f8))
- deprecate DaprPubSub.subscribe, which never delivers, and the unimplemented binding shapes [FND-4892] (#4861) ([ec21c48](https://github.com/atlanhq/application-sdk/commit/ec21c48))
- serve APPLICATION_MODE lazily so an unrecognised value no longer stops the SDK importing [FND-4890] (#4867) ([3db2729](https://github.com/atlanhq/application-sdk/commit/3db2729))

## [0.57.0] - 2026-11-11

### Features

- capture skipped records as one run artifact and mark the run PARTIAL_SUCCESS [FND-4881] (#4852) ([e66422d](https://github.com/atlanhq/application-sdk/commit/e66422d))
- flag test-only SDK extras in [project.dependencies] with D018 [FND-4657] (#4850) ([301b4a4](https://github.com/atlanhq/application-sdk/commit/301b4a4))
- flag imports of removed SDK modules (B009) and give connector-imported private names public homes [FND-4661] (#4844) ([dfa7cfb](https://github.com/atlanhq/application-sdk/commit/dfa7cfb))
- deprecate the transformers helper modules and re-home the YAML-template helpers [FND-4690] (#4838) ([c8e5cd9](https://github.com/atlanhq/application-sdk/commit/c8e5cd9))

### Bug fixes

- default deploy.dapr.secretstore to the app's credentials and flag credential apps without it (K030) [FND-4871] (#4848) ([8d4d4e5](https://github.com/atlanhq/application-sdk/commit/8d4d4e5))
- accept the handler's FileUploadResponse in download_file_from_upload_response; deprecate the v2 server/fastapi surface [FND-4692] (#4841) ([4d9d1f9](https://github.com/atlanhq/application-sdk/commit/4d9d1f9))
- treat the credential_guid route as supported; stop the SDK tripping legacy_credential_ref's warning [FND-4691] (#4837) ([7c11461](https://github.com/atlanhq/application-sdk/commit/7c11461))
- combined-mode handler /ready mirrors the co-hosted worker's readiness [FND-4644] (#4835) ([fc575c9](https://github.com/atlanhq/application-sdk/commit/fc575c9))
- deprecate the unwired Heracles helpers and CapacityPool, record one @observability metric, and stop installing debug handlers at import [FND-4650] (#4820) ([fbcb5c0](https://github.com/atlanhq/application-sdk/commit/fbcb5c0))
- bound every read of the Temporal core /metrics endpoint with one shared helper [FND-4643] (#4817) ([17899fc](https://github.com/atlanhq/application-sdk/commit/17899fc))
- keep a retired shim's reusable until C002 reports zero copies, enforced by a test [FND-4654] (#4815) ([30ce771](https://github.com/atlanhq/application-sdk/commit/30ce771))
- hold GitHub Actions updates 7 days, stop auto-merging action majors, and record the 3-day Renovate exception [FND-4651] (#4809) ([44cb7c1](https://github.com/atlanhq/application-sdk/commit/44cb7c1))

### Other changes

- refactor(testing): delete test_utils, make the full_dag deprecation gate-visible, deprecate BaseIntegrationTest and LogCollector [FND-4659] (#4851) ([18709d8](https://github.com/atlanhq/application-sdk/commit/18709d8))
- refactor(testing): move setup_routes, scale_data_generator and the parity CLI behind private modules with deprecated aliases [FND-4660] (#4842) ([66b4948](https://github.com/atlanhq/application-sdk/commit/66b4948))
- refactor: deprecate app/ re-export shims, drop transfer no-ops, move arrow helper to common [FND-4693] (#4836) ([8ccf131](https://github.com/atlanhq/application-sdk/commit/8ccf131))

## [0.56.1] - 2026-11-09

### Bug fixes

- certify gates fail closed (deps install, whole-tree contract drift via SDK regeneration), keep the GitHub token out of app code across certify and the CI reusables, and move conditional shell out of run: blocks [FND-4244] (#4731) ([c33607d](https://github.com/atlanhq/application-sdk/commit/c33607d))
- document orjson depth and integer limits in O001 (#4798) ([377cd57](https://github.com/atlanhq/application-sdk/commit/377cd57))
- update ruff to v0.17.4 (#4799) ([b1af4c0](https://github.com/atlanhq/application-sdk/commit/b1af4c0))

## [0.56.0] - 2026-11-05

### Features

- P064/P065 flag offloaded work a cancel cannot stop [FND-4711] (#4770) ([2ed7a20](https://github.com/atlanhq/application-sdk/commit/2ed7a20))

### Bug fixes

- route SDR disk pressure to the host volume operator (#4755) ([b74ec61](https://github.com/atlanhq/application-sdk/commit/b74ec61))
- require the deployment object store and fail startup with a named config error (#4780) ([d95a018](https://github.com/atlanhq/application-sdk/commit/d95a018))
- D017 false positive on compliant code (1 repo) (#4769) ([4c8085a](https://github.com/atlanhq/application-sdk/commit/4c8085a))

## [0.55.0] - 2026-11-05

### Features

- deprecate the SDK's shim extras for v4.0.0 and warn on them with D017 [FND-4255] (#4756) ([ce11eb2](https://github.com/atlanhq/application-sdk/commit/ce11eb2))

### Bug fixes

- resync drops a redundant `enable-e2e: true` instead of refusing tests.yaml [FND-4540] (#4735) ([32921b7](https://github.com/atlanhq/application-sdk/commit/32921b7))

### Other changes

- build: test conformance against this tree's SDK and declare Python 3.11-3.14 on all three packages [FND-4256] (#4763) ([4ee8480](https://github.com/atlanhq/application-sdk/commit/4ee8480))
- chore(ci): replace isort with ruff import sorting and track pre-commit hooks with Renovate (#4727) ([d8a2e5c](https://github.com/atlanhq/application-sdk/commit/d8a2e5c))

## [0.54.0] - 2026-11-03

### Features

- FND-4503 P001 no-op opt-out safe swap; P001, P015 and P053 lane after-shapes and decided defaults (#4705) ([84e9007](https://github.com/atlanhq/application-sdk/commit/84e9007))
- migrate-orchestration safe swaps and decided defaults for P004, P005 [FND-4517] (#4708) ([a8e5c7c](https://github.com/atlanhq/application-sdk/commit/a8e5c7c))
- D016 requires-python must admit the runtime image's Python (#4684) ([a752ff2](https://github.com/atlanhq/application-sdk/commit/a752ff2))
- FND-4417 migrate-deprecated-symbols safe-swap marks, decided defaults and owner blocks (#4621) ([8510e49](https://github.com/atlanhq/application-sdk/commit/8510e49))

### Bug fixes

- remove the auto-fix-vulnerabilities reusable workflow (#4717) ([84438ef](https://github.com/atlanhq/application-sdk/commit/84438ef))
- one jittered retry helper, resettable Dapr readiness gates, gateway-404 retry at the store seam (#4716) ([c7ecde8](https://github.com/atlanhq/application-sdk/commit/c7ecde8))
- correct P023's fix guidance (1 repo) (#4711) ([a17fa9a](https://github.com/atlanhq/application-sdk/commit/a17fa9a))
- L006 false positive on compliant code (1 repo) (#4712) ([32207d4](https://github.com/atlanhq/application-sdk/commit/32207d4))
- FND-4520 migrate-storage incremental marker default and SDK seams in the cross-run state block (#4706) ([da81921](https://github.com/atlanhq/application-sdk/commit/da81921))
- FND-4521 migrate-deprecated-symbols decided defaults for deprecated error classes (#4707) ([59674c5](https://github.com/atlanhq/application-sdk/commit/59674c5))
- one path normaliser, AzureClient teardown, idempotent lock acquire, late heartbeat [FND-4285] (#4693) ([8223361](https://github.com/atlanhq/application-sdk/commit/8223361))

## [0.53.1] - 2026-11-01

### Bug fixes

- FND-4386 migrate-storage decided defaults and key vs hand-off rule (#4604) ([b70ae24](https://github.com/atlanhq/application-sdk/commit/b70ae24))
- L006 false positive on compliant code (1 repo) (#4645) ([049d279](https://github.com/atlanhq/application-sdk/commit/049d279))
- O001 false positive on compliant code (1 repo) (#4648) ([c936442](https://github.com/atlanhq/application-sdk/commit/c936442))
- D004 false positive on compliant code (1 repo) (#4650) ([490c0c3](https://github.com/atlanhq/application-sdk/commit/490c0c3))
- FND-4385 P028 guidance keeps creator gaps open (#4603) ([a2e2ae9](https://github.com/atlanhq/application-sdk/commit/a2e2ae9))
- FND-4313 v3 upgrade guide sends SQL metadata to SqlApp, query logs to App (#4552) ([d78c39e](https://github.com/atlanhq/application-sdk/commit/d78c39e))
- T005 false positive on compliant code (1 repo) (#4652) ([b04fe85](https://github.com/atlanhq/application-sdk/commit/b04fe85))

### Other changes

- chore(deps): update non-critical python dependencies (#4519) ([28cc215](https://github.com/atlanhq/application-sdk/commit/28cc215))

## [0.53.0] - 2026-10-28

### Features

- declared-source agent_json (format 2), normalized at ingress so apps need no change; refused refs go to the user [FND-4407] (#4610) ([a276a30](https://github.com/atlanhq/application-sdk/commit/a276a30))

### Bug fixes

- retire the Porter CNAB workflow that never ran (FND-4422) (#4623) ([ddaa95b](https://github.com/atlanhq/application-sdk/commit/ddaa95b))
- stop E012 flagging validators, protocol dunders and build tooling (#4616) ([6e5caef](https://github.com/atlanhq/application-sdk/commit/6e5caef))
- fix L006, L009 and L002 false positives (#4617) ([e25752b](https://github.com/atlanhq/application-sdk/commit/e25752b))
- stop E004/E007/E009/E020 false positives with provable exemptions (#4619) ([d6750c1](https://github.com/atlanhq/application-sdk/commit/d6750c1))
- block on a credential config the object store confirms missing (#4615) ([81a2dec](https://github.com/atlanhq/application-sdk/commit/81a2dec))

## [0.52.1] - 2026-10-23

### Bug fixes

- FND-4311 K015 and P016 recognise apps on SDK template bases (#4551) ([2ee6f98](https://github.com/atlanhq/application-sdk/commit/2ee6f98))
- FND-4315 P015 target shape by key set; retirement is one ledger status per merge (#4553) ([93555eb](https://github.com/atlanhq/application-sdk/commit/93555eb))
- FND-4314 JsonFileReader notice keeps pandas values; run() ids from App context (#4550) ([95cb1b4](https://github.com/atlanhq/application-sdk/commit/95cb1b4))

## [0.52.0] - 2026-10-22

### Features

- P023 follows one hop into sync helpers and covers the missing blocking calls (#4515) ([780d837](https://github.com/atlanhq/application-sdk/commit/780d837))
- serve an app's real handler and metadata, config and file routes from the consolidated host (atlan-application-sdk-api) (#4058) ([e563097](https://github.com/atlanhq/application-sdk/commit/e563097))

### Bug fixes

- run per-entrypoint auth and metadata hooks over SDR (#4518) ([07e32eb](https://github.com/atlanhq/application-sdk/commit/07e32eb))
- exempt E020 per-object 4xx skips from the raise fix (#4512) ([5774aba](https://github.com/atlanhq/application-sdk/commit/5774aba))
- E007 accepts a per-item None after a durable residual record (#4491) ([aed2c4a](https://github.com/atlanhq/application-sdk/commit/aed2c4a))
- resolve pre-raise logs with L009's fix instead of L004/E005 enrichment (#4492) ([2613e20](https://github.com/atlanhq/application-sdk/commit/2613e20))
- K007 is not auto-fixable; Renovate owns the toolkit bump (#4493) ([f8b90d7](https://github.com/atlanhq/application-sdk/commit/f8b90d7))

### Other changes

- chore(deps): move conformance lock to authlib 1.9.1 (#4564) ([a21af5f](https://github.com/atlanhq/application-sdk/commit/a21af5f))
- chore(deps): certifi>=2026.10.19 for the conformance lock and the api package (GHSA-6q48-6c7w-9gw2) (#4523) ([826c15a](https://github.com/atlanhq/application-sdk/commit/826c15a))

## [0.51.1] - 2026-10-19

### Bug fixes

- break the 0.51.0 import cycle and gate releases on an installed-wheel smoke test (#4487) ([dd910c8](https://github.com/atlanhq/application-sdk/commit/dd910c8))

## [0.51.0] - 2026-10-19

### Features

- FND-4155 re-export Temporal ApplicationError as TemporalApplicationError (#4464) ([a49e2dd](https://github.com/atlanhq/application-sdk/commit/a49e2dd))
- E007 flags a broad except that logs then returns an empty sentinel [FND-4080] (#4455) ([5c3cc69](https://github.com/atlanhq/application-sdk/commit/5c3cc69))

### Bug fixes

- resync adds TWINGATE_SHARED_KEY to explicit tests.yaml secrets mappings [FND-4174] (#4481) ([33a3253](https://github.com/atlanhq/application-sdk/commit/33a3253))
- FND-4162 migrate-orchestration skill lessons from sweep 1 (#4470) ([9ea48b7](https://github.com/atlanhq/application-sdk/commit/9ea48b7))
- E012 false positive on compliant code (1 repo) (#4467) ([c8ca1be](https://github.com/atlanhq/application-sdk/commit/c8ca1be))
- L006 false positive on compliant code (1 repo) (#4468) ([7fbf884](https://github.com/atlanhq/application-sdk/commit/7fbf884))
- FND-4152 BaseMetadataExtractor notice names App for non-SQL sources (#4462) ([b8257f4](https://github.com/atlanhq/application-sdk/commit/b8257f4))
- E010 false positive on compliant code (1 repo) (#4461) ([27560b3](https://github.com/atlanhq/application-sdk/commit/27560b3))
- retry and classify the blobstorage gateway's transient "no Route matched" 404 (#4303) ([cfbfdff](https://github.com/atlanhq/application-sdk/commit/cfbfdff))

### Other changes

- chore(deps): update dependency ruff to v0.17.1 (#4451) ([71c8ac9](https://github.com/atlanhq/application-sdk/commit/71c8ac9))

## [0.50.2] - 2026-10-16

### Bug fixes

- E007 false positive on compliant code (1 repo) (#4428) ([a998fcd](https://github.com/atlanhq/application-sdk/commit/a998fcd))
- correct D003's fix guidance (1 repo) (#4427) ([045f420](https://github.com/atlanhq/application-sdk/commit/045f420))
- correct O001's fix guidance (1 repo) (#4429) ([1682259](https://github.com/atlanhq/application-sdk/commit/1682259))
- L006 false positive on compliant code (1 repo) (#4422) ([4d53dea](https://github.com/atlanhq/application-sdk/commit/4d53dea))
- correct P019's fix guidance (1 repo) (#4423) ([71f76d8](https://github.com/atlanhq/application-sdk/commit/71f76d8))
- E016 false positive on compliant code (1 repo) (#4413) ([1f701b5](https://github.com/atlanhq/application-sdk/commit/1f701b5))
- retire Dependabot config in favour of the Renovate preset [FND-4034] (#4415) ([fc19e58](https://github.com/atlanhq/application-sdk/commit/fc19e58))

## [0.50.1] - 2026-10-15

### Bug fixes

- FND-4015 resolve duplicate contract class names by module in the ledger generator and B005 (#4404) ([902cc90](https://github.com/atlanhq/application-sdk/commit/902cc90))
- B005 false positive when a sibling entrypoint's fields are recorded under the same contract name (#4379) ([61a66c4](https://github.com/atlanhq/application-sdk/commit/61a66c4))
- FND-3733 register TreeSelectionExtractionInput and lock SDK 3.49.0 (#4391) ([a6c793d](https://github.com/atlanhq/application-sdk/commit/a6c793d))
- FND-3981 require MaxItems on set, tuple, Sequence and every other collection field (#4400) ([4fdac1f](https://github.com/atlanhq/application-sdk/commit/4fdac1f))
- FND-3964 P015 skips lists of plain values; P059 flags JSON text in contract fields (#4393) ([e0e60bc](https://github.com/atlanhq/application-sdk/commit/e0e60bc))
- FND-3962 correct migrate-storage retirement, delivery and tier guidance (#4389) ([3768167](https://github.com/atlanhq/application-sdk/commit/3768167))

## [0.50.0] - 2026-10-14

### Features

- assert which asset types lineage connects (expected_lineage_edges) (#4380) ([54bee54](https://github.com/atlanhq/application-sdk/commit/54bee54))

### Bug fixes

- resolve bump-version PR required checks by skipping jobs inside the gated reusables (FND-3947) (#4385) ([095df87](https://github.com/atlanhq/application-sdk/commit/095df87))

## [0.49.0] - 2026-10-14

### Features

- FND-3733 TreeSelectionExtractionInput for tree-picker filters (#4349) ([a678fce](https://github.com/atlanhq/application-sdk/commit/a678fce))
- flag Atlas entities emitted as raw dicts instead of pyatlan_v9 assets (FND-3929) (#4371) ([23dc6c0](https://github.com/atlanhq/application-sdk/commit/23dc6c0))

### Bug fixes

- FND-3914 P001 reports a subclass that inherits the class-keyword opt-out (#4356) ([dc14441](https://github.com/atlanhq/application-sdk/commit/dc14441))
- dispatch /gate-check as the fleet App so its verdict settles [FND-3934] (#4373) ([d9e2527](https://github.com/atlanhq/application-sdk/commit/d9e2527))
- make T004, T008, T013, T014, T015 and T023 migration rules (suggest-only) (#4370) ([79e3b0e](https://github.com/atlanhq/application-sdk/commit/79e3b0e))
- route S001/S002 to a person; S002 skips standalone utility scripts (#4369) ([219fd5e](https://github.com/atlanhq/application-sdk/commit/219fd5e))

## [0.48.0] - 2026-10-13

### Features

- request e2e and release gates by PR comment, not label (#4359) ([27c734c](https://github.com/atlanhq/application-sdk/commit/27c734c))
- network source probes prototype and ADR-0021 source validation (#4358) ([4017e57](https://github.com/atlanhq/application-sdk/commit/4017e57))

### Bug fixes

- L006 false positive on compliant code (1 repo) (#4345) ([90e6888](https://github.com/atlanhq/application-sdk/commit/90e6888))
- E004 false positive on compliant code (1 repo) (#4344) ([63e2783](https://github.com/atlanhq/application-sdk/commit/63e2783))
- E007 false positive on compliant code (1 repo) (#4341) ([daf6176](https://github.com/atlanhq/application-sdk/commit/daf6176))
- correct S001's fix guidance (1 repo) (#4342) ([5bb467b](https://github.com/atlanhq/application-sdk/commit/5bb467b))

## [0.47.0] - 2026-10-13

### Features

- flag BaseClient subclasses that are never closed, and close() overrides that skip super() (FND-3778) (#4325) ([ec6cf27](https://github.com/atlanhq/application-sdk/commit/ec6cf27))
- add E021 for a DEPENDENCY_UNAVAILABLE error overridden to USER audience (#4328) ([4c4b381](https://github.com/atlanhq/application-sdk/commit/4c4b381))
- bind parameters in BaseSQLClient.run_query (#4310) ([63c9b34](https://github.com/atlanhq/application-sdk/commit/63c9b34))
- render every non-ci commit type in changelogs, and make bump-version PR CI opt-in via gate-check [FND-3748] (#4306) ([7a41e84](https://github.com/atlanhq/application-sdk/commit/7a41e84))

### Bug fixes

- correct T014's fix guidance (1 repo) (#4323) ([bb3cc63](https://github.com/atlanhq/application-sdk/commit/bb3cc63))
- E010 false positive on compliant code (1 repo) (#4322) ([6e55b5d](https://github.com/atlanhq/application-sdk/commit/6e55b5d))
- hard gate blocks on a source that stays unavailable or rate-limited at its final attempt, a behaviour change (FND-3774) (#4324) ([b4e845b](https://github.com/atlanhq/application-sdk/commit/b4e845b))
- T005 false positive on compliant code (1 repo) (#4317) ([f60319e](https://github.com/atlanhq/application-sdk/commit/f60319e))
- E007 false positive on compliant code (1 repo) (#4319) ([0b8260e](https://github.com/atlanhq/application-sdk/commit/0b8260e))
- L006 false positive on compliant code (1 repo) (#4315) ([85b81d4](https://github.com/atlanhq/application-sdk/commit/85b81d4))
- E018 false positive on compliant code (1 repo) (#4314) ([316b3e8](https://github.com/atlanhq/application-sdk/commit/316b3e8))
- correct E014's fix guidance (1 repo) (#4320) ([f6fb7eb](https://github.com/atlanhq/application-sdk/commit/f6fb7eb))
- E004 false positive on compliant code (1 repo) (#4307) ([79f23bb](https://github.com/atlanhq/application-sdk/commit/79f23bb))
- E020 false positive on compliant code (1 repo) (#4308) ([bd7f9f2](https://github.com/atlanhq/application-sdk/commit/bd7f9f2))
- F008 allows retryable SOURCE_UNAVAILABLE raises; E004/E007 accept a classifier proven by its annotation and a typed cause= under from None (#4302) ([50722b6](https://github.com/atlanhq/application-sdk/commit/50722b6))
- correct D003's fix guidance (1 repo) (#4304) ([6cc57dd](https://github.com/atlanhq/application-sdk/commit/6cc57dd))
- confirm connection-delete purged the seed root instead of deleting it from the runner [FND-3572] (#4300) ([90ab880](https://github.com/atlanhq/application-sdk/commit/90ab880))
- keep a repo's two-store value across bootstrap --resync [FND-3656] (#4298) ([f6738e3](https://github.com/atlanhq/application-sdk/commit/f6738e3))
- K004 no longer requires manifest.json of system apps (#4292) ([42c47a3](https://github.com/atlanhq/application-sdk/commit/42c47a3))

### Other changes

- refactor(storage): run App.upload through the persist engine — manifest, local markers, shared path guard (FND-3796) (#4332) ([f7db8f8](https://github.com/atlanhq/application-sdk/commit/f7db8f8))
- chore(deps): update non-critical python dependencies (#4326) ([c45afae](https://github.com/atlanhq/application-sdk/commit/c45afae))

## [0.46.0] - 2026-10-09

### Features

- T026 checks the e2e harness base against the app's declared type [FND-3558] (#4286) ([1da9b58](https://github.com/atlanhq/application-sdk/commit/1da9b58))
- refuse new required fields on existing contracts [FND-3597] (#4279) ([a069892](https://github.com/atlanhq/application-sdk/commit/a069892))
- FND-3555 P026 becomes auto-fixable as judgment (#4256) ([79cc64a](https://github.com/atlanhq/application-sdk/commit/79cc64a))
- require deprecated before sunset on contract ledger fields [FND-3596] (#4272) ([470534c](https://github.com/atlanhq/application-sdk/commit/470534c))
- FND-3556 P054 becomes auto-fixable as judgment (#4255) ([039ba8f](https://github.com/atlanhq/application-sdk/commit/039ba8f))

### Bug fixes

- T005 false positive on compliant code (1 repo) (#4270) ([b5ea451](https://github.com/atlanhq/application-sdk/commit/b5ea451))
- correct D003's fix guidance (1 repo) (#4269) ([943d484](https://github.com/atlanhq/application-sdk/commit/943d484))

### Other changes

- chore(deps): lock file maintenance (#4267) ([eb84623](https://github.com/atlanhq/application-sdk/commit/eb84623))

## [0.45.0] - 2026-10-08

### Features

- FND-3521 add TreeSelection, a payload-safe type for tree-widget selections (#4241) ([01cd774](https://github.com/atlanhq/application-sdk/commit/01cd774))

### Bug fixes

- K018 skips args wired to non-value widgets (SageV2 preflight) (#4242) ([3adaf46](https://github.com/atlanhq/application-sdk/commit/3adaf46))

## [0.44.1] - 2026-10-08

### Bug fixes

- P001 is a migration rule that names its fields and guides the fix (#4235) ([b7774d4](https://github.com/atlanhq/application-sdk/commit/b7774d4))

## [0.44.0] - 2026-10-07

### Features

- add P055 OneToManyLinkFromParent rule (FND-3490) (#4225) ([764fa3a](https://github.com/atlanhq/application-sdk/commit/764fa3a))

### Bug fixes

- correct P001's fix guidance (1 repo) (#4224) ([05a45e2](https://github.com/atlanhq/application-sdk/commit/05a45e2))
- P016 advises renaming to the tile name behind a legacy alias (#4228) ([6cfb108](https://github.com/atlanhq/application-sdk/commit/6cfb108))
- P013/P014 resolve aliases over same-named contracts via by_name_all [FND-3461] (#4209) ([4df59d3](https://github.com/atlanhq/application-sdk/commit/4df59d3))

### Other changes

- chore(contract-toolkit): release v0.30.0 (#4218) ([1f16973](https://github.com/atlanhq/application-sdk/commit/1f16973))

## [0.43.1] - 2026-10-07

### Bug fixes

- sync SDK contract registry with atlan-application-sdk 3.42.0 (#4203) ([fa871e7](https://github.com/atlanhq/application-sdk/commit/fa871e7))
- retire the app-side Renovate auto-approve workflow (#4201) ([163f5be](https://github.com/atlanhq/application-sdk/commit/163f5be))

## [0.43.0] - 2026-10-06

### Features

- four migration skills and a B007 false-positive fix (FND-3097, FND-3098, FND-3099, FND-3100) (#4180) ([891ee76](https://github.com/atlanhq/application-sdk/commit/891ee76))
- add a preflight gate warmup tier with a stateless warmup probe, PENDING verdicts and category-gated hard mode, plus driver-level read cancellation and a worker-free handler (FND-3237) (#4130) ([f6a0eaa](https://github.com/atlanhq/application-sdk/commit/f6a0eaa))
- remediation references and skill hand-off for every rule (FND-3088) (#4076) ([ea29dcd](https://github.com/atlanhq/application-sdk/commit/ea29dcd))
- FND-3140 unique entrypoint contract class names and conformance K027 (#4102) ([1eb754a](https://github.com/atlanhq/application-sdk/commit/1eb754a))

### Bug fixes

- consume the e2e label after each run and let Release Gate read the e2e commit status (FND-3411) (#4195) ([1b78117](https://github.com/atlanhq/application-sdk/commit/1b78117))
- stop re-running PR-verified CI on merge queue and release, and reject refused Renovate locks in the gate (#4184) ([3230926](https://github.com/atlanhq/application-sdk/commit/3230926))
- FND-3384 P030 guidance covers working bridges and the conversion recipe (#4182) ([9e6726a](https://github.com/atlanhq/application-sdk/commit/9e6726a))
- FND-3292 D010 guidance checks the import site is live before adding [sql] (#4151) ([5d4e34d](https://github.com/atlanhq/application-sdk/commit/5d4e34d))
- FND-3367 F007 guidance names the error audience and voice (#4176) ([323f036](https://github.com/atlanhq/application-sdk/commit/323f036))
- cut fleet CI billed jobs by collapsing job fan-out, right-sizing runners and retiring per-repo SARIF and dashboard workflows (#4170) ([ba684e4](https://github.com/atlanhq/application-sdk/commit/ba684e4))
- keep run_query connect and close off the event loop, add conformance rule P054 (#4167) ([28e24be](https://github.com/atlanhq/application-sdk/commit/28e24be))
- L004 false positive on compliant code (1 repos) (#4179) ([1434113](https://github.com/atlanhq/application-sdk/commit/1434113))
- T001 always accepts the integration marker (#4178) ([2fcc900](https://github.com/atlanhq/application-sdk/commit/2fcc900))
- L017 and L004 guidance agrees with ruff (G201, BLE001) (#4165) ([8e244aa](https://github.com/atlanhq/application-sdk/commit/8e244aa))
- E018 false positive on compliant code (1 repos) (#4149) ([071055b](https://github.com/atlanhq/application-sdk/commit/071055b))
- cut redundant fleet CI runs from superseded pushes, scheduled sweeps, Renovate rebases and auto-approve fan-out (#4159) ([c5006a0](https://github.com/atlanhq/application-sdk/commit/c5006a0))
- E005 false positive on compliant code (1 repos) (#4148) ([7a92c4d](https://github.com/atlanhq/application-sdk/commit/7a92c4d))
- retire the auto-fix.yml bootstrap shim (#4157) ([5800da9](https://github.com/atlanhq/application-sdk/commit/5800da9))
- FND-3299 score a crashed integration job as failing, not absent (#4153) ([45f1c04](https://github.com/atlanhq/application-sdk/commit/45f1c04))
- FND-3094 recognise run() on SDK template bases as the entrypoint (#4078) ([2cab46f](https://github.com/atlanhq/application-sdk/commit/2cab46f))

### Other changes

- chore(deps): update non-critical python dependencies (#4121) ([48eb23f](https://github.com/atlanhq/application-sdk/commit/48eb23f))

## [0.42.1] - 2026-10-05

### Bug fixes

- B005/P015/D009 guidance, and the lane's per-rule fix guidance folded into E004/E008/L004/T003/T013 (#4137) ([15477d5](https://github.com/atlanhq/application-sdk/commit/15477d5))

## [0.42.0] - 2026-10-02

### Features

- introduce CurrentStateStore with run-scoped state, and type the incremental contracts (#4074) ([20db225](https://github.com/atlanhq/application-sdk/commit/20db225))

### Bug fixes

- E008 false positive on compliant code (1 repos) (#4095) ([dba9356](https://github.com/atlanhq/application-sdk/commit/dba9356))
- carry dataforge-lifecycle through the tests.yaml scaffold [FND-3089] (#4077) ([2508834](https://github.com/atlanhq/application-sdk/commit/2508834))

## [0.41.0] - 2026-09-30

### Features

- FND-3017 rename the first-party Renovate group to atlan framework dependencies (#4056) ([0b5caab](https://github.com/atlanhq/application-sdk/commit/0b5caab))

### Bug fixes

- E005 false positive on compliant code (1 repos) (#4088) ([1e9f30f](https://github.com/atlanhq/application-sdk/commit/1e9f30f))
- T025 is not auto-fixable (#4092) ([9e7f811](https://github.com/atlanhq/application-sdk/commit/9e7f811))
- L004 false positive on compliant code (1 repos) (#4090) ([7554098](https://github.com/atlanhq/application-sdk/commit/7554098))
- E004 false positive on compliant code (1 repos) (#4085) ([410c1e4](https://github.com/atlanhq/application-sdk/commit/410c1e4))
- correct L021's rule labels and document T005's no-raise marker (#4084) ([d4178ec](https://github.com/atlanhq/application-sdk/commit/d4178ec))
- harden storage primitives and fix incremental state correctness (#4070) ([e738386](https://github.com/atlanhq/application-sdk/commit/e738386))

## [0.40.1] - 2026-09-29

### Bug fixes

- P037 no longer crashes on required keyword-only parameters (#4053) ([9a8367d](https://github.com/atlanhq/application-sdk/commit/9a8367d))

## [0.40.0] - 2026-09-29

### Features

- FND-2981 group SDK, conformance and contract-toolkit bumps into one Renovate PR (#4027) ([d6d1af7](https://github.com/atlanhq/application-sdk/commit/d6d1af7))
- add P053 LocalCredentialRouting for hand-rolled credential routing (#4030) ([f0a0efb](https://github.com/atlanhq/application-sdk/commit/f0a0efb))
- route workflow-input credentials centrally with route_credentials (#4029) ([5ef14b8](https://github.com/atlanhq/application-sdk/commit/5ef14b8))

### Bug fixes

- delete F017/F018 and the no-ops scheduled for 0.40.0 (#4049) ([1584bad](https://github.com/atlanhq/application-sdk/commit/1584bad))
- mirror exclude_table_regex and pin SDK 3.39.1 (#4045) ([d5f3f98](https://github.com/atlanhq/application-sdk/commit/d5f3f98))
- D003 credits dialect schemes loaded through the SDK SQL client (FND-2983) (#4021) ([160447f](https://github.com/atlanhq/application-sdk/commit/160447f))
- O001 terminal state for externally byte-consumed json.dumps (FND-2509) (#4022) ([c9d0b5a](https://github.com/atlanhq/application-sdk/commit/c9d0b5a))
- F011 sees run_in_thread probes P031 prescribes (FND-2509) (#4023) ([831c97c](https://github.com/atlanhq/application-sdk/commit/831c97c))

## [0.39.1] - 2026-09-27

### Bug fixes

- FND-2570 expand SDK-imported aliases in B005 and correct E019's fix form (#3988) ([5a5c880](https://github.com/atlanhq/application-sdk/commit/5a5c880))
- FND-2584 P023 flags only blocking requests calls, not constructors (#3974) ([98c4217](https://github.com/atlanhq/application-sdk/commit/98c4217))
- FND-2584 F008 resolves SDK error ancestry for caught-type matching (#3973) ([71472e8](https://github.com/atlanhq/application-sdk/commit/71472e8))
- D003 recognises SQLAlchemy entry-point dialects as used (#3967) ([0e488cc](https://github.com/atlanhq/application-sdk/commit/0e488cc))

### Other changes

- chore(deps): update dependency ruff to v0.16.9 (#4010) ([af034be](https://github.com/atlanhq/application-sdk/commit/af034be))
- chore(contract-toolkit): release v0.27.0 (#3991) ([1f9a363](https://github.com/atlanhq/application-sdk/commit/1f9a363))

## [0.39.0] - 2026-09-24

### Features

- separate conformance from tests — F016 checks scenarios are defined, never runs them (#3963) ([51521f4](https://github.com/atlanhq/application-sdk/commit/51521f4))
- P052 flags app-side serialization that bypasses entity_bytes (#3966) ([91d2740](https://github.com/atlanhq/application-sdk/commit/91d2740))

## [0.38.0] - 2026-09-23

### Features

- connector-review merge gate, warn-only (#3919) ([2544502](https://github.com/atlanhq/application-sdk/commit/2544502))
- name the build in the App lifecycle messages, drop the log attributes (#3928) ([db5da5f](https://github.com/atlanhq/application-sdk/commit/db5da5f))

### Bug fixes

- repoint E020 at the typed-catch shape and F020 at a live directive (#3958) ([f9be355](https://github.com/atlanhq/application-sdk/commit/f9be355))
- L010 exempts resource-id tokens used as URL path segments (#3954) ([0b1b7ef](https://github.com/atlanhq/application-sdk/commit/0b1b7ef))
- D003 flags app constraint floors; O001 and P001 prescription gaps (#3956) ([6931047](https://github.com/atlanhq/application-sdk/commit/6931047))
- name O001's byte-changing orjson defaults in the prescription (#3945) ([486c78f](https://github.com/atlanhq/application-sdk/commit/486c78f))
- keep the redacted stack in L004's credential-safe form (#3947) ([ec22928](https://github.com/atlanhq/application-sdk/commit/ec22928))
- re-verify canonical references against the three reference apps (FND-2702) (#3949) ([bfef916](https://github.com/atlanhq/application-sdk/commit/bfef916))
- E004 sanitizer exemption is warning+; preflight builds typed rows inline (#3941) ([aa71d7f](https://github.com/atlanhq/application-sdk/commit/aa71d7f))
- FND-2569 S001 skips prose values and credential-name alias maps (#3934) ([a9c02ce](https://github.com/atlanhq/application-sdk/commit/a9c02ce))
- FND-2501 treat SDK App-family run() as workflow context and report its I/O as P021 (#3932) ([34041df](https://github.com/atlanhq/application-sdk/commit/34041df))
- FND-2501 carry a typed error on AuthOutput and surface it from test_auth (#3939) ([6105ad1](https://github.com/atlanhq/application-sdk/commit/6105ad1))
- FND-2569 E004 sanitized-log exemption needs warning+, record E004/F005 deadlock (#3933) ([85308e5](https://github.com/atlanhq/application-sdk/commit/85308e5))
- expand same-module type aliases before B005 retype check (FND-2569) (#3935) ([8f34735](https://github.com/atlanhq/application-sdk/commit/8f34735))
- preserve private-atlanhq-dep opt-ins on always-overwrite shims (#3936) ([3da9f16](https://github.com/atlanhq/application-sdk/commit/3da9f16))
- L021 prescription: order after L001, scope T201, flag formatter churn (#3940) ([4d978a9](https://github.com/atlanhq/application-sdk/commit/4d978a9))
- O001 must warn that orjson bypasses `default=` for native types (#3913) ([3d8c31b](https://github.com/atlanhq/application-sdk/commit/3d8c31b))
- E007 treats a typed-data return of the caught exception as compliant (#3938) ([d925da5](https://github.com/atlanhq/application-sdk/commit/d925da5))
- honour --exclude in F016 entrypoint discovery (FND-2682) (#3925) ([dc79551](https://github.com/atlanhq/application-sdk/commit/dc79551))

## [0.37.0] - 2026-09-22

### Features

- grade preflight scenarios from the test job's report (#3908) ([bb4a27d](https://github.com/atlanhq/application-sdk/commit/bb4a27d))
- let a caller run the preflight leg with --with-tests (#3904) ([d329643](https://github.com/atlanhq/application-sdk/commit/d329643))

### Bug fixes

- a reference that is a suppression must declare a terminal_state (#3906) ([bc715b0](https://github.com/atlanhq/application-sdk/commit/bc715b0))
- license the suppressions six rules already call compliant (#3907) ([5d1270f](https://github.com/atlanhq/application-sdk/commit/5d1270f))

### Other changes

- ci(testing): wake the pinned dataforge e2e source before a run, pause it after (FND-1992) (#3909) ([d1c887a](https://github.com/atlanhq/application-sdk/commit/d1c887a))

## [0.36.1] - 2026-09-22

### Bug fixes

- P001 taught the wrong lesson about what is blocked (#3902) ([544e96e](https://github.com/atlanhq/application-sdk/commit/544e96e))
- rule feedback from an auto-fixable remediation run (#3891) ([ba7e8ea](https://github.com/atlanhq/application-sdk/commit/ba7e8ea))

## [0.36.0] - 2026-09-21

### Features

- reclassify P021, P036 and P051 as migration rules (#3892) ([25b3a49](https://github.com/atlanhq/application-sdk/commit/25b3a49))
- reclassify the primary-mechanical K-series rules as auto-fixable (#3889) ([db2c7f6](https://github.com/atlanhq/application-sdk/commit/db2c7f6))

### Bug fixes

- E004 exempts a broad catch that returns the exception as typed data (#3890) ([618c413](https://github.com/atlanhq/application-sdk/commit/618c413))
- F019's checks= gate reads the rows, not the node type (#3888) ([f0190db](https://github.com/atlanhq/application-sdk/commit/f0190db))
- B005/B006 guard a contract exposed under a module-level alias (#3884) ([90e6989](https://github.com/atlanhq/application-sdk/commit/90e6989))
- F019 reads the behavioural summary it tells you to write (#3885) ([81b634b](https://github.com/atlanhq/application-sdk/commit/81b634b))
- resolve module-level contract aliases in the preflight registry (#3883) ([bd39dff](https://github.com/atlanhq/application-sdk/commit/bd39dff))
- resolve a caught AppError's to_failure_details() in F019 (#3880) ([3fea5cd](https://github.com/atlanhq/application-sdk/commit/3fea5cd))
- E004 exempts a severed re-raise that redacts its cause (#3879) ([5bf3370](https://github.com/atlanhq/application-sdk/commit/5bf3370))

### Other changes

- chore(deps): update non-critical python dependencies (#3856) ([7e82e71](https://github.com/atlanhq/application-sdk/commit/7e82e71))

## [0.35.0] - 2026-09-21

### Features

- classify every app-facing rule as auto-fixable or migration and make fixes reference-app driven (#3873) ([ce0e355](https://github.com/atlanhq/application-sdk/commit/ce0e355))

### Bug fixes

- emit a typed FailureCategory from the SDK's remaining untyped raise sites (#3857) ([45a8be1](https://github.com/atlanhq/application-sdk/commit/45a8be1))

## [0.34.0] - 2026-09-19

### Features

- gate symbol removals against the last release, and stop apps importing SDK privates (#3844) ([c928cce](https://github.com/atlanhq/application-sdk/commit/c928cce))

### Bug fixes

- restore the last two names #3685 removed without a migration window (#3853) ([4fc1ce8](https://github.com/atlanhq/application-sdk/commit/4fc1ce8))
- restore the gate symbols #3685 removed, as deprecated aliases (#3843) ([cd13c20](https://github.com/atlanhq/application-sdk/commit/cd13c20))

## [0.33.0] - 2026-09-18

### Features

- add the preflight F-series with checks, CI leg and investigation guides (#3710) ([83e35a5](https://github.com/atlanhq/application-sdk/commit/83e35a5))

### Bug fixes

- type read-only / unwritable local-write OSError at the activity boundary (#3829) ([af1a299](https://github.com/atlanhq/application-sdk/commit/af1a299))
- coalesce fleet Renovate sweeps, and drop the labels duplicating every Tests run (#3820) ([85d6656](https://github.com/atlanhq/application-sdk/commit/85d6656))

## [0.32.0] - 2026-09-17

### Features

- every app-facing rule names a compliant file; fix_locus only where it is not the obvious place (#3637) ([d0dd826](https://github.com/atlanhq/application-sdk/commit/d0dd826))
- add D015 for a pyright exclude that clobbers the defaults (#3811) ([3fc60e0](https://github.com/atlanhq/application-sdk/commit/3fc60e0))
- add a bootstrap prelude with a two-run fixpoint cap (#3808) ([f2ab040](https://github.com/atlanhq/application-sdk/commit/f2ab040))

### Bug fixes

- B005 stops reporting the four changes that are not breaks (#3640) ([77e6e8f](https://github.com/atlanhq/application-sdk/commit/77e6e8f))
- stop Renovate PRs stalling unmerged and unreported (#3813) ([38e8c08](https://github.com/atlanhq/application-sdk/commit/38e8c08))
- mirror transformed_files on the extraction output contracts (#3812) ([9e6a769](https://github.com/atlanhq/application-sdk/commit/9e6a769))

## [0.31.1] - 2026-09-16

### Bug fixes

- give build-and-publish.yaml an lfs slot so bootstrap stops deleting it (#3804) ([ec09fdc](https://github.com/atlanhq/application-sdk/commit/ec09fdc))
- make B001 see SqlApp's deprecated run()-override shims (FND-2143) (#3803) ([1569993](https://github.com/atlanhq/application-sdk/commit/1569993))
- give vulnerability-scan.yml an lfs slot so bootstrap stops deleting it (#3798) ([0aab930](https://github.com/atlanhq/application-sdk/commit/0aab930))

## [0.31.0] - 2026-09-15

### Features

- add D014, banning an absolute-dated uv resolver fence (#3780) ([b9b9df9](https://github.com/atlanhq/application-sdk/commit/b9b9df9))

### Bug fixes

- raise instead of publishing raw source rows for an Asset mapper (FND-2056) (#3785) ([2c567bf](https://github.com/atlanhq/application-sdk/commit/2c567bf))
- collapse checks.yml and the SARIF upload into thin reusable callers (#3779) ([92643f8](https://github.com/atlanhq/application-sdk/commit/92643f8))

## [0.30.0] - 2026-09-14

### Features

- add D012/D013 for the uv PyPI index pin (#3758) ([633d9ae](https://github.com/atlanhq/application-sdk/commit/633d9ae))

### Other changes

- chore(contract-toolkit): release v0.26.0 (#3772) ([345ceaa](https://github.com/atlanhq/application-sdk/commit/345ceaa))
- chore(deps): update dependency ruff to v0.16.7 (#3767) ([c23d8ed](https://github.com/atlanhq/application-sdk/commit/c23d8ed))
- chore(contract-toolkit): release v0.25.2 (#3729) ([46cbd03](https://github.com/atlanhq/application-sdk/commit/46cbd03))

## [0.29.0] - 2026-09-09

### Features

- declare SDK-owned asset artifacts with the model, not a hand-written envelope (#3725) ([2d85710](https://github.com/atlanhq/application-sdk/commit/2d85710))
- resolve source-available and compose-overlay per e2e suite (#3724) ([ab6dd7f](https://github.com/atlanhq/application-sdk/commit/ab6dd7f))

### Bug fixes

- resolve K004 outputs against both contract layouts (#3733) ([2ec12d3](https://github.com/atlanhq/application-sdk/commit/2ec12d3))
- update github/codeql-action digest to b96794f (#3728) ([2c3f759](https://github.com/atlanhq/application-sdk/commit/2c3f759))
- slot every tests-reusable input in the bootstrap template (#3718) ([ac9f2fa](https://github.com/atlanhq/application-sdk/commit/ac9f2fa))
- accept the GHCR base mirror in I001 (#3686) ([d1b5c90](https://github.com/atlanhq/application-sdk/commit/d1b5c90))

## [0.28.0] - 2026-09-08

### Features

- add K021 filter-string-acceptance rule (CONNECT-1333/1389) (#3653) ([3161bed](https://github.com/atlanhq/application-sdk/commit/3161bed))

### Bug fixes

- give upload retries their own artifact name (#3711) ([8cecc5d](https://github.com/atlanhq/application-sdk/commit/8cecc5d))
- K018 resolves ambiguous contract names as a union (#3712) ([8e52778](https://github.com/atlanhq/application-sdk/commit/8e52778))
- recognise App.upload_refs() as a sanctioned SDR upload path (#3707) ([130cd95](https://github.com/atlanhq/application-sdk/commit/130cd95))
- register workflow_slug on the SDK contract field mirrors (#3705) ([b2cfcdc](https://github.com/atlanhq/application-sdk/commit/b2cfcdc))
- update dependency ruff to v0.16.6 (#3672) ([17baed0](https://github.com/atlanhq/application-sdk/commit/17baed0))

### Other changes

- chore(contract-toolkit): release v0.25.1 (#3692) ([61610c1](https://github.com/atlanhq/application-sdk/commit/61610c1))
- chore(contract-toolkit): release v0.25.0 (#3622) ([a145c58](https://github.com/atlanhq/application-sdk/commit/a145c58))

## [0.27.0] - 2026-09-03

### Features

- centralize connector review kit (#3644) ([82f8687](https://github.com/atlanhq/application-sdk/commit/82f8687))

### Bug fixes

- P001 also catches the opt-out removed from a contract that needs it (#3630) ([8fd12e7](https://github.com/atlanhq/application-sdk/commit/8fd12e7))

## [0.26.0] - 2026-09-02

### Features

- P051 — SDR app below the interactive-setup SDK floor (#3598) ([acc5e16](https://github.com/atlanhq/application-sdk/commit/acc5e16))
- add K018/K019/K020 for connector config-key drift (#3555) ([773ac49](https://github.com/atlanhq/application-sdk/commit/773ac49))

### Bug fixes

- P003 exempts classes that override code emission (#3616) ([3909ce2](https://github.com/atlanhq/application-sdk/commit/3909ce2))
- P013/P014 resolve boundary types the way Python does (#3618) ([786f3e2](https://github.com/atlanhq/application-sdk/commit/786f3e2))
- K009 false-positive shapes (#3601) ([ac75e62](https://github.com/atlanhq/application-sdk/commit/ac75e62))
- K011 false-positive shapes (#3586) ([99439f6](https://github.com/atlanhq/application-sdk/commit/99439f6))
- D010 false-positive shapes (#3585) ([76867f1](https://github.com/atlanhq/application-sdk/commit/76867f1))
- I005 false-positive shapes (#3587) ([b257c58](https://github.com/atlanhq/application-sdk/commit/b257c58))

### Other changes

- chore(contract-toolkit): release v0.24.0 (#3602) ([dd5fd53](https://github.com/atlanhq/application-sdk/commit/dd5fd53))
- chore(conformance): P025 false-positive shapes (#3584) ([75b2ad2](https://github.com/atlanhq/application-sdk/commit/75b2ad2))

## [0.25.0] - 2026-08-31

### Features

- P023 covers the data-scale blocking calls the fleet actually makes (#3566) ([720ac0f](https://github.com/atlanhq/application-sdk/commit/720ac0f))
- publish the persistent-artifacts seam and enforce it (CONNECT-1275) (#3523) ([d854e00](https://github.com/atlanhq/application-sdk/commit/d854e00))
- ban locale-dependent text file IO (P046) (FND-924) (#3466) ([67c81f3](https://github.com/atlanhq/application-sdk/commit/67c81f3))
- scaffold application_sdk/testing/harness/ (FND-238) (#3433) ([997b697](https://github.com/atlanhq/application-sdk/commit/997b697))

### Bug fixes

- atomic FileReference materialisation and per-path lock (CONNECT-1126) (#3520) ([24ba8fd](https://github.com/atlanhq/application-sdk/commit/24ba8fd))
- gate conformance SARIF upload on code-scanning availability (FND-1149, FND-1150) (#3553) ([38b10af](https://github.com/atlanhq/application-sdk/commit/38b10af))
- B005 false-positive shapes (#3477) ([7ef432e](https://github.com/atlanhq/application-sdk/commit/7ef432e))
- I003 false-positive shapes (#3478) ([1e701b3](https://github.com/atlanhq/application-sdk/commit/1e701b3))
- L004 false-positive shapes (#3474) ([678595d](https://github.com/atlanhq/application-sdk/commit/678595d))
- B005 false positives from bare-class-name ledger identity (#3471) ([47c5f84](https://github.com/atlanhq/application-sdk/commit/47c5f84))
- P014 false-positive shapes (#3472) ([13a63fc](https://github.com/atlanhq/application-sdk/commit/13a63fc))
- log gate blocks as ERROR with audience classification (FND-901) (#3492) ([22d2095](https://github.com/atlanhq/application-sdk/commit/22d2095))
- P013 false-positive shapes (#3475) ([38ba374](https://github.com/atlanhq/application-sdk/commit/38ba374))
- alarm when a lock refusal outlives the reaper (FND-909) (#3505) ([a24b5ae](https://github.com/atlanhq/application-sdk/commit/a24b5ae))
- P003 reads codes held in a module-level constant (#3473) ([13ce559](https://github.com/atlanhq/application-sdk/commit/13ce559))
- D011 accepts an upper-bound-only specifier (#3468) ([f579514](https://github.com/atlanhq/application-sdk/commit/f579514))
- update github/codeql-action digest to cdf488f (#3442) ([5fc6dbb](https://github.com/atlanhq/application-sdk/commit/5fc6dbb))

### Other changes

- chore(deps): update dependency ruff to v0.16.5 (#3518) ([5e9d9a7](https://github.com/atlanhq/application-sdk/commit/5e9d9a7))
- chore(testing): freeze testing/full_dag and make it visible to B001 (FND-245) (#3485) ([ce69c07](https://github.com/atlanhq/application-sdk/commit/ce69c07))
- refactor(testing): re-express BaseE2ETest over the shared harness, in place (FND-225) (#3476) ([4b50db6](https://github.com/atlanhq/application-sdk/commit/4b50db6))
- refactor(testing): split e2e client.py into async Atlas and AE readers (FND-242) (#3438) ([75da7fb](https://github.com/atlanhq/application-sdk/commit/75da7fb))

## [0.24.0] - 2026-08-25

### Features

- K017 — a declared artifact schema its own writer contradicts (FND-693) (#3414) ([06b431d](https://github.com/atlanhq/application-sdk/commit/06b431d))
- accept legacy Temporal workflow types as inbound-only aliases (#3132) ([bd90391](https://github.com/atlanhq/application-sdk/commit/bd90391))

### Bug fixes

- report Release Gate on merge-queue branches (FND-851) (#3418) ([2f8c97c](https://github.com/atlanhq/application-sdk/commit/2f8c97c))

## [0.23.0] - 2026-08-25

### Features

- require an artifact schema on every entrypoint FileReference (FND-687) (#3389) ([e68790c](https://github.com/atlanhq/application-sdk/commit/e68790c))
- add D011, a BLOCK rule for the conformance suite's own dependency contract (FND-419) (#3373) ([6df3953](https://github.com/atlanhq/application-sdk/commit/6df3953))
- native --rule runner scoping + per-rule doc files (#3372) ([fc4b272](https://github.com/atlanhq/application-sdk/commit/fc4b272))
- support multi-entrypoint apps across the e2e and integration tiers (#3286) ([3af3bba](https://github.com/atlanhq/application-sdk/commit/3af3bba))

### Bug fixes

- tell a stale bounded-lock refusal from a broken build (FND-782) (#3384) ([38f933f](https://github.com/atlanhq/application-sdk/commit/38f933f))
- E010 no longer fires on enumerate/subscript-inspected gather results (#3364) ([7c57e9b](https://github.com/atlanhq/application-sdk/commit/7c57e9b))
- update dependency ruff to v0.16.4 (#3365) ([d4caaa3](https://github.com/atlanhq/application-sdk/commit/d4caaa3))
- remove obsolete P041 rule (#3367) ([ca58617](https://github.com/atlanhq/application-sdk/commit/ca58617))

### Other changes

- chore(contract-toolkit): release v0.22.1 (#3304) ([afad725](https://github.com/atlanhq/application-sdk/commit/afad725))

## [0.22.0] - 2026-08-21

### Features

- rule-level remediation scoping, docker-build gate, apply-unverifiable mode (FND-18) (#3264) ([374cb11](https://github.com/atlanhq/application-sdk/commit/374cb11))

### Bug fixes

- make the vendored bootstrap scaffold lint-clean in any caller (FND-445) (#3350) ([255b529](https://github.com/atlanhq/application-sdk/commit/255b529))
- update github/codeql-action digest to db488dd (#3348) ([dc7a493](https://github.com/atlanhq/application-sdk/commit/dc7a493))
- fail the tenant lease where the missing grant can be named (FND-702) (#3341) ([fafa0b4](https://github.com/atlanhq/application-sdk/commit/fafa0b4))
- stop bootstrap --resync dropping per-repo CI config (FND-604) (#3283) ([e1adc0f](https://github.com/atlanhq/application-sdk/commit/e1adc0f))
- pin the B006 ledger remedy to the checker's own version (FND-607) (#3284) ([88a2419](https://github.com/atlanhq/application-sdk/commit/88a2419))

## [0.21.0] - 2026-08-18

### Features

- make application_sdk.errors the enforced public error contract (CONNECT-970) (#3266) ([0e8508e](https://github.com/atlanhq/application-sdk/commit/0e8508e))
- add P044 for app-level prefix transfers (FND-433) (#3263) ([bf1287e](https://github.com/atlanhq/application-sdk/commit/bf1287e))

### Bug fixes

- resolve D003 import names from the target repo's env (FND-433) (#3260) ([a290191](https://github.com/atlanhq/application-sdk/commit/a290191))

### Other changes

- chore(contract-toolkit): release v0.22.0 (#3261) ([9a5bf21](https://github.com/atlanhq/application-sdk/commit/9a5bf21))

## [0.20.1] - 2026-08-17

### Bug fixes

- feed e2e evidence and cross-CSP coverage to the test-readiness scorecard (FND-33, FND-34) (#3245) ([752808d](https://github.com/atlanhq/application-sdk/commit/752808d))
- give the commits shim a real reusable, retire docstring-coverage (FND-381) (#3236) ([ca132f2](https://github.com/atlanhq/application-sdk/commit/ca132f2))

## [0.20.0] - 2026-08-17

### Features

- graduate P030 + seven WARN rules to BLOCK; customer-impact line required in every BLOCK rationale (FND-311) (#3169) ([34c541a](https://github.com/atlanhq/application-sdk/commit/34c541a))

## [0.19.1] - 2026-08-14

### Bug fixes

- let apps own their coverage floor and GHCR base opt-in (FND-361) (#3215) ([6bef6a9](https://github.com/atlanhq/application-sdk/commit/6bef6a9))

## [0.19.0] - 2026-08-14

### Features

- add bootstrap --resync for scaffold drift (FND-356) (#3210) ([42b5a53](https://github.com/atlanhq/application-sdk/commit/42b5a53))
- add granular 0-touch levers under --enforce (FND-347) (#3206) ([ee37002](https://github.com/atlanhq/application-sdk/commit/ee37002))
- lane-model fleet preset + per-PR delivered-deps in the fleet scanner (#3129) ([893c6ba](https://github.com/atlanhq/application-sdk/commit/893c6ba))

### Bug fixes

- update dependency @openprose/reactor-devtools to ^0.3.0 (#3167) ([17d2774](https://github.com/atlanhq/application-sdk/commit/17d2774))
- update github/codeql-action digest to ff2f1c6 (#3196) ([c79c926](https://github.com/atlanhq/application-sdk/commit/c79c926))
- make CI toolchain downloads survive a CDN outage (FND-287) (#3176) ([e28e9f8](https://github.com/atlanhq/application-sdk/commit/e28e9f8))

### Other changes

- refactor(runtime): move the offload and progress seams to a dependency-neutral substrate (FND-316) (#3189) ([55bda27](https://github.com/atlanhq/application-sdk/commit/55bda27))
- chore(contract-toolkit): release v0.21.1 (#3144) ([b6a467e](https://github.com/atlanhq/application-sdk/commit/b6a467e))
- chore(contract-toolkit): release v0.21.0 (#3126) ([f87e56b](https://github.com/atlanhq/application-sdk/commit/f87e56b))

## [0.18.0] - 2026-08-11

### Features

- add K014 requiring an explicit release_model in atlan.yaml (#3119) ([b831330](https://github.com/atlanhq/application-sdk/commit/b831330))
- add D010/P040/P041/B007/T020-T024 from the SDR fleet sweep (#2894) ([ff1d8d1](https://github.com/atlanhq/application-sdk/commit/ff1d8d1))
- add O005 UnresolvedAppNamePlaceholder (#3094) ([d4ff03d](https://github.com/atlanhq/application-sdk/commit/d4ff03d))
- add O006 DirectRocksdictImport rule (#3089) ([70fe46e](https://github.com/atlanhq/application-sdk/commit/70fe46e))
- K013 flags DAG nodes whose app_name disagrees with the app that runs them (#3056) ([9426832](https://github.com/atlanhq/application-sdk/commit/9426832))
- run every e2e suite against an AWS/Azure/GCP tenant matrix (#2997) ([338595e](https://github.com/atlanhq/application-sdk/commit/338595e))
- extend P023 to tree-scale filesystem work in async defs (#2988) ([a828e22](https://github.com/atlanhq/application-sdk/commit/a828e22))
- let bootstrap carry an app's pre-commit system deps (#2904) ([1beb7df](https://github.com/atlanhq/application-sdk/commit/1beb7df))
- promote L002 to block for app production code (#2902) ([6c16247](https://github.com/atlanhq/application-sdk/commit/6c16247))

### Bug fixes

- only re-run e2e when the e2e label is the one just added (#3065) ([5f6c52f](https://github.com/atlanhq/application-sdk/commit/5f6c52f))
- exempt redaction-boundary log calls from L004/E005 (#3032) ([2eeaa5e](https://github.com/atlanhq/application-sdk/commit/2eeaa5e))
- split conformance package bumps into a dedicated auto-merged Renovate PR (#3041) ([c4cec09](https://github.com/atlanhq/application-sdk/commit/c4cec09))
- update github/codeql-action digest to 5595cca (#2993) ([13a49e1](https://github.com/atlanhq/application-sdk/commit/13a49e1))
- update github/codeql-action digest to d1ba80a (#2967) ([aa5d5cf](https://github.com/atlanhq/application-sdk/commit/aa5d5cf))
- mirror Input.app_name in SDK contract base registry (#2964) ([e07ea56](https://github.com/atlanhq/application-sdk/commit/e07ea56))
- resolve log app_name per-entrypoint from workflow input (#2951) ([1f2b24c](https://github.com/atlanhq/application-sdk/commit/1f2b24c))
- update github/codeql-action digest to f205ea1 (#2944) ([907626f](https://github.com/atlanhq/application-sdk/commit/907626f))

### Other changes

- chore(contract-toolkit): release v0.20.0 (#3046) ([ba7e46c](https://github.com/atlanhq/application-sdk/commit/ba7e46c))
- chore(contract-toolkit): release v0.19.2 (#2959) ([7ddd1fa](https://github.com/atlanhq/application-sdk/commit/7ddd1fa))
- chore(contract-toolkit): release v0.19.1 (#2864) ([bf33c1c](https://github.com/atlanhq/application-sdk/commit/bf33c1c))

## [0.17.0] - 2026-07-23

### Features

- add T019 AsyncioTestLoopScopeUnset test-quality rule (#2859) ([c89a78c](https://github.com/atlanhq/application-sdk/commit/c89a78c))
- per-tier coverage scorecard + re-enable emission (#2858) ([0e6fe02](https://github.com/atlanhq/application-sdk/commit/0e6fe02))
- add T018 — integration tier deselected by addopts (#2857) ([993ff9f](https://github.com/atlanhq/application-sdk/commit/993ff9f))

### Other changes

- chore(deps): lock file maintenance (#2855) ([fa43824](https://github.com/atlanhq/application-sdk/commit/fa43824))
- chore(deps): lock file maintenance (#2846) ([70c6816](https://github.com/atlanhq/application-sdk/commit/70c6816))

## [0.16.0] - 2026-07-22

### Features

- detect silent auto-merge-not-armed PRs in fleet scanner (#2832) ([a22bd6b](https://github.com/atlanhq/application-sdk/commit/a22bd6b))
- add P037/P038/P039 SDR-readiness rules (#2824) ([19474a0](https://github.com/atlanhq/application-sdk/commit/19474a0))
- test-readiness scorecard generator + CI publish (#2819) ([b82292f](https://github.com/atlanhq/application-sdk/commit/b82292f))

### Bug fixes

- revert unpublished 0.16.0 bump and hand-edited changelog (#2842) ([cbe4f08](https://github.com/atlanhq/application-sdk/commit/cbe4f08))
- update actions/checkout action to v7 (#2836) ([72eda8e](https://github.com/atlanhq/application-sdk/commit/72eda8e))
- update conformance action templates (#2835) ([c3efc38](https://github.com/atlanhq/application-sdk/commit/c3efc38))
- P016 recognizes DAG-routed secondary entrypoints (route/card split) (#2825) ([c2d78ed](https://github.com/atlanhq/application-sdk/commit/c2d78ed))
- run upload asset validation in an isolated child process (CNCT-85) (#2769) ([143e2d3](https://github.com/atlanhq/application-sdk/commit/143e2d3))
- regenerate contract-toolkit conformance baseline on release (#2808) ([1775f65](https://github.com/atlanhq/application-sdk/commit/1775f65))

### Other changes

- chore(deps): lock file maintenance (#2840) ([ea352e0](https://github.com/atlanhq/application-sdk/commit/ea352e0))
- chore(deps): lock file maintenance (#2834) ([d7f8ba7](https://github.com/atlanhq/application-sdk/commit/d7f8ba7))
- chore(deps): lock file maintenance (#2827) ([c36f434](https://github.com/atlanhq/application-sdk/commit/c36f434))
- chore(deps): lock file maintenance (#2821) ([03e9aca](https://github.com/atlanhq/application-sdk/commit/03e9aca))
- chore(deps): lock file maintenance (#2816) ([41785f7](https://github.com/atlanhq/application-sdk/commit/41785f7))
- chore(deps): lock file maintenance (#2814) ([d5b3bd2](https://github.com/atlanhq/application-sdk/commit/d5b3bd2))
- chore(deps): lock file maintenance (#2797) ([ce5f1d7](https://github.com/atlanhq/application-sdk/commit/ce5f1d7))
- chore(deps): lock file maintenance (#2794) ([665a29f](https://github.com/atlanhq/application-sdk/commit/665a29f))

## [0.15.0] - 2026-07-20

### Features

- add K011/K012 release-readiness guards (#2756) ([98b66b0](https://github.com/atlanhq/application-sdk/commit/98b66b0))

### Bug fixes

- contract-toolkit conformance prose/rules → self-hosted runner (#2792) ([a8d86c2](https://github.com/atlanhq/application-sdk/commit/a8d86c2))
- stop shipping the renovate-pkl-sync glue to new repos (PR2 Stage 4b) (#2790) ([cac4e79](https://github.com/atlanhq/application-sdk/commit/cac4e79))
- K002 skips legacy-import check for Credential.pkl contracts (#2742) ([cf2ec85](https://github.com/atlanhq/application-sdk/commit/cf2ec85))

### Other changes

- chore(deps): lock file maintenance (#2786) ([7c58823](https://github.com/atlanhq/application-sdk/commit/7c58823))
- chore(deps): lock file maintenance (#2775) ([ddba13e](https://github.com/atlanhq/application-sdk/commit/ddba13e))
- chore(deps): lock file maintenance (#2772) ([7a17675](https://github.com/atlanhq/application-sdk/commit/7a17675))
- chore(deps): lock file maintenance (#2771) ([e38d6a1](https://github.com/atlanhq/application-sdk/commit/e38d6a1))
- chore(deps): lock file maintenance (#2755) ([b22cade](https://github.com/atlanhq/application-sdk/commit/b22cade))
- chore(deps): lock file maintenance (#2752) ([d88272f](https://github.com/atlanhq/application-sdk/commit/d88272f))
- chore(deps): lock file maintenance (#2750) ([cb70168](https://github.com/atlanhq/application-sdk/commit/cb70168))
- chore(deps): lock file maintenance (#2748) ([2ef8474](https://github.com/atlanhq/application-sdk/commit/2ef8474))
- chore(deps): lock file maintenance (#2740) ([afcd63d](https://github.com/atlanhq/application-sdk/commit/afcd63d))
- chore(deps): lock file maintenance (#2730) ([25f8c08](https://github.com/atlanhq/application-sdk/commit/25f8c08))

## [0.14.0] - 2026-07-15

### Features

- deprecate BaseSDRIntegrationTest; T003 flags it fleet-wide (#2721) ([d828a4f](https://github.com/atlanhq/application-sdk/commit/d828a4f))
- preflight-gate rules P032-P035 (BLDX-1545) (#2665) ([013d486](https://github.com/atlanhq/application-sdk/commit/013d486))
- add T016+T017 e2e queue-isolation rules (#2698) ([010e121](https://github.com/atlanhq/application-sdk/commit/010e121))
- migrate cross-repo call sites to atlan-app-fleet App token (#2635) ([44b9323](https://github.com/atlanhq/application-sdk/commit/44b9323))
- SDR-QA gap coverage — obs upload + per-type asset counts (#2609) ([929cf18](https://github.com/atlanhq/application-sdk/commit/929cf18))

### Bug fixes

- P028 no longer flags object-store keys embedding a qualifiedName (#2719) ([eed14f6](https://github.com/atlanhq/application-sdk/commit/eed14f6))
- accept agent-mode e2e test as T002 SDR coverage (#2696) ([60c7c19](https://github.com/atlanhq/application-sdk/commit/60c7c19))
- E004 exempts broad excepts that re-raise with the trace intact (#2650) ([aab37f1](https://github.com/atlanhq/application-sdk/commit/aab37f1))
- D003 recognises SQLAlchemy dialect-string drivers as used (#2649) ([7993db5](https://github.com/atlanhq/application-sdk/commit/7993db5))
- migrate renovate-pkl-sync.yaml to App token, fix bootstrap template (#2686) ([d45e8fb](https://github.com/atlanhq/application-sdk/commit/d45e8fb))
- matrix the e2e suite (one job per file); retire xdist opt-in (#2683) ([6574e71](https://github.com/atlanhq/application-sdk/commit/6574e71))
- opt-in pytest-xdist parallelism for the e2e suite (#2668) ([37a32d4](https://github.com/atlanhq/application-sdk/commit/37a32d4))
- recognise project-local _assert_* helpers in T005/T007 (#2644) ([961389e](https://github.com/atlanhq/application-sdk/commit/961389e))

### Other changes

- chore(deps): lock file maintenance (#2726) ([d686133](https://github.com/atlanhq/application-sdk/commit/d686133))
- chore(deps): lock file maintenance (#2705) ([456ffe7](https://github.com/atlanhq/application-sdk/commit/456ffe7))
- chore(deps): lock file maintenance (#2704) ([5f2a533](https://github.com/atlanhq/application-sdk/commit/5f2a533))
- chore(deps): lock file maintenance (#2695) ([92c3626](https://github.com/atlanhq/application-sdk/commit/92c3626))
- chore(deps): lock file maintenance (#2693) ([88f9234](https://github.com/atlanhq/application-sdk/commit/88f9234))
- chore(deps): lock file maintenance (#2692) ([9d0e11d](https://github.com/atlanhq/application-sdk/commit/9d0e11d))
- chore(deps): lock file maintenance (#2688) ([68c35ba](https://github.com/atlanhq/application-sdk/commit/68c35ba))
- chore(deps): lock file maintenance (#2663) ([68d83bd](https://github.com/atlanhq/application-sdk/commit/68d83bd))
- chore(deps): lock file maintenance (#2662) ([f0af450](https://github.com/atlanhq/application-sdk/commit/f0af450))
- chore(deps): lock file maintenance (#2659) ([0644017](https://github.com/atlanhq/application-sdk/commit/0644017))
- chore(deps): lock file maintenance (#2658) ([ce86392](https://github.com/atlanhq/application-sdk/commit/ce86392))
- chore(deps): lock file maintenance (#2656) ([6a24b46](https://github.com/atlanhq/application-sdk/commit/6a24b46))
- chore(deps): lock file maintenance (#2653) ([3abd128](https://github.com/atlanhq/application-sdk/commit/3abd128))
- chore(deps): lock file maintenance (#2643) ([1417fb5](https://github.com/atlanhq/application-sdk/commit/1417fb5))
- chore(deps): lock file maintenance (#2629) ([c2ad002](https://github.com/atlanhq/application-sdk/commit/c2ad002))
- chore(deps): lock file maintenance (#2625) ([cc84eb1](https://github.com/atlanhq/application-sdk/commit/cc84eb1))
- chore(deps): lock file maintenance (#2620) ([6544f17](https://github.com/atlanhq/application-sdk/commit/6544f17))
- chore(deps): lock file maintenance (#2615) ([3c6fa00](https://github.com/atlanhq/application-sdk/commit/3c6fa00))
- chore(deps): lock file maintenance (#2612) ([dd2e092](https://github.com/atlanhq/application-sdk/commit/dd2e092))
- chore(deps): lock file maintenance (#2610) ([21617ca](https://github.com/atlanhq/application-sdk/commit/21617ca))
- chore(deps): lock file maintenance (#2601) ([4d7cd6b](https://github.com/atlanhq/application-sdk/commit/4d7cd6b))
- chore(deps): lock file maintenance (#2598) ([185e650](https://github.com/atlanhq/application-sdk/commit/185e650))
- chore(deps): lock file maintenance (#2595) ([50bd25a](https://github.com/atlanhq/application-sdk/commit/50bd25a))

## [0.13.0] - 2026-07-08

### Features

- default two-store: true in the tests.yaml bootstrap template (#2593) ([4b68806](https://github.com/atlanhq/application-sdk/commit/4b68806))
- add contract-toolkit hygiene rules and fix K002 false positive (#2584) ([8181eca](https://github.com/atlanhq/application-sdk/commit/8181eca))
- add K006 rule for manifest-vs-contract field validation (#2560) ([7114ceb](https://github.com/atlanhq/application-sdk/commit/7114ceb))

### Bug fixes

- remediate error-handling, logging, and optimization findings (#2573) ([460d7f2](https://github.com/atlanhq/application-sdk/commit/460d7f2))
- add opt-in two-store SDR posture to the full-DAG suite (#2586) ([bf87f36](https://github.com/atlanhq/application-sdk/commit/bf87f36))
- include S-series (security) in default remediation scope (#2570) ([269730b](https://github.com/atlanhq/application-sdk/commit/269730b))
- resolve B005/B006 contract fields across inheritance (#2557) ([ad9fddf](https://github.com/atlanhq/application-sdk/commit/ad9fddf))
- add P031 rule for shared-default-executor offload (#2556) ([76d92b2](https://github.com/atlanhq/application-sdk/commit/76d92b2))

### Other changes

- chore(deps): lock file maintenance (#2591) ([4736ccd](https://github.com/atlanhq/application-sdk/commit/4736ccd))
- chore(deps): lock file maintenance (#2582) ([d7e773a](https://github.com/atlanhq/application-sdk/commit/d7e773a))
- chore(deps): lock file maintenance (#2581) ([c7dc3e9](https://github.com/atlanhq/application-sdk/commit/c7dc3e9))
- chore(deps): lock file maintenance (#2578) ([c29599b](https://github.com/atlanhq/application-sdk/commit/c29599b))
- chore(deps): lock file maintenance (#2569) ([8ab4b65](https://github.com/atlanhq/application-sdk/commit/8ab4b65))
- chore(deps): lock file maintenance (#2562) ([5ef50d6](https://github.com/atlanhq/application-sdk/commit/5ef50d6))
- chore(deps): lock file maintenance (#2559) ([8b938d1](https://github.com/atlanhq/application-sdk/commit/8b938d1))
- chore(deps): lock file maintenance (#2558) ([e25500d](https://github.com/atlanhq/application-sdk/commit/e25500d))
- chore(deps): lock file maintenance (#2546) ([dd263ff](https://github.com/atlanhq/application-sdk/commit/dd263ff))

## [0.12.0] - 2026-07-07

### Features

- add T005-T015 test-quality rules for coverage meaningfulness (#2540) ([4a8bfb6](https://github.com/atlanhq/application-sdk/commit/4a8bfb6))
- bundle Dapr component YAMLs into the SDK wheel (#2531) ([80bd999](https://github.com/atlanhq/application-sdk/commit/80bd999))

### Bug fixes

- P029 requires extraction_method top-level + exempts non-agent entrypoints (#2536) ([a6b604b](https://github.com/atlanhq/application-sdk/commit/a6b604b))

### Other changes

- chore(deps): lock file maintenance (#2542) ([9da8605](https://github.com/atlanhq/application-sdk/commit/9da8605))
- chore(deps): lock file maintenance (#2539) ([657d744](https://github.com/atlanhq/application-sdk/commit/657d744))
- chore(deps): lock file maintenance (#2535) ([6cf2cc2](https://github.com/atlanhq/application-sdk/commit/6cf2cc2))
- chore(deps): lock file maintenance (#2530) ([5fddad4](https://github.com/atlanhq/application-sdk/commit/5fddad4))
- chore(deps): lock file maintenance (#2528) ([4b7a42d](https://github.com/atlanhq/application-sdk/commit/4b7a42d))

## [0.11.3] - 2026-07-06

### Bug fixes

- exempt tests/integration/ from P017 construction/lifecycle checks (#2515) ([3b5e7ff](https://github.com/atlanhq/application-sdk/commit/3b5e7ff))

### Other changes

- chore(deps): lock file maintenance (#2522) ([5b48681](https://github.com/atlanhq/application-sdk/commit/5b48681))
- chore(deps): lock file maintenance (#2519) ([573bc5b](https://github.com/atlanhq/application-sdk/commit/573bc5b))
- chore(deps): lock file maintenance (#2509) ([d1e2263](https://github.com/atlanhq/application-sdk/commit/d1e2263))

## [0.11.2] - 2026-07-05

### Bug fixes

- mechanically remediate C001/C002 CI findings (#2504) ([f386ed9](https://github.com/atlanhq/application-sdk/commit/f386ed9))
- honor --help/-h on bootstrap without side effects (#2506) ([0fb6287](https://github.com/atlanhq/application-sdk/commit/0fb6287))

### Other changes

- chore(deps): lock file maintenance (#2502) ([edf7ef2](https://github.com/atlanhq/application-sdk/commit/edf7ef2))

## [0.11.1] - 2026-07-04

### Bug fixes

- skip P030 for apps with no publish stage (#2500) ([01e3d6c](https://github.com/atlanhq/application-sdk/commit/01e3d6c))
- suppress T201 inline in build_conformance_args.py (#2486) ([58accfc](https://github.com/atlanhq/application-sdk/commit/58accfc))

### Other changes

- chore(deps): lock file maintenance (#2501) ([b21b1e4](https://github.com/atlanhq/application-sdk/commit/b21b1e4))
- chore(deps): lock file maintenance (#2493) ([4130b08](https://github.com/atlanhq/application-sdk/commit/4130b08))
- chore(deps): lock file maintenance (#2491) ([9756039](https://github.com/atlanhq/application-sdk/commit/9756039))
- chore(deps): lock file maintenance (#2484) ([7c24a41](https://github.com/atlanhq/application-sdk/commit/7c24a41))

## [0.11.0] - 2026-07-03

### Features

- add SourceUnavailableError for customer-controlled source systems (#2476) ([4ba7158](https://github.com/atlanhq/application-sdk/commit/4ba7158))

### Bug fixes

- bootstrap contract ledger scaffold + discovery path bug (#2483) ([3240021](https://github.com/atlanhq/application-sdk/commit/3240021))

### Other changes

- chore(deps): lock file maintenance (#2474) ([afccf21](https://github.com/atlanhq/application-sdk/commit/afccf21))
- chore(deps): lock file maintenance (#2472) ([55b90d5](https://github.com/atlanhq/application-sdk/commit/55b90d5))
- chore(deps): lock file maintenance (#2465) ([82a1f3c](https://github.com/atlanhq/application-sdk/commit/82a1f3c))
- chore(deps): lock file maintenance (#2460) ([1f8f7a6](https://github.com/atlanhq/application-sdk/commit/1f8f7a6))
- chore(deps): lock file maintenance (#2459) ([fa95c66](https://github.com/atlanhq/application-sdk/commit/fa95c66))
- chore(deps): lock file maintenance (#2453) ([4feedd8](https://github.com/atlanhq/application-sdk/commit/4feedd8))

## [0.10.0] - 2026-07-01

### Features

- schedule force-refresh runs of the conformance suite (#2451) ([ec43c58](https://github.com/atlanhq/application-sdk/commit/ec43c58))
- add generated-artifact freshness CI gate (BLDX-1414) (#2440) ([2944741](https://github.com/atlanhq/application-sdk/commit/2944741))
- add S-series secret-hygiene rules S001/S002 (BLDX-1419) (#2436) ([c75dc75](https://github.com/atlanhq/application-sdk/commit/c75dc75))
- add K003/K004/K005 generated-artifact freshness rules (BLDX-1414) (#2439) ([eb6d142](https://github.com/atlanhq/application-sdk/commit/eb6d142))
- T004 DevEntrypointRequiresAppModule (BLDX-1520) (#2448) ([766b4ce](https://github.com/atlanhq/application-sdk/commit/766b4ce))

### Bug fixes

- vendor run-conformance-detect action + arg-builder script into consumer repos (#2445) ([ce42367](https://github.com/atlanhq/application-sdk/commit/ce42367))

### Other changes

- chore(deps): lock file maintenance (#2452) ([d5026de](https://github.com/atlanhq/application-sdk/commit/d5026de))
- chore(deps): lock file maintenance (#2449) ([1f6fa90](https://github.com/atlanhq/application-sdk/commit/1f6fa90))
- ci(conformance): fix age_days test date arithmetic across month boundary (#2443) ([781cb78](https://github.com/atlanhq/application-sdk/commit/781cb78))

## [0.9.0] - 2026-06-30

### Features

- add --enforce flag for soft-rollout mode (#2426) ([daec2ea](https://github.com/atlanhq/application-sdk/commit/daec2ea))
- add SDR-readiness rules P029, P030, T002, T003 (#2425) ([1a7917d](https://github.com/atlanhq/application-sdk/commit/1a7917d))
- add E020 HttpFailureToEmptyReturn (BLDX-1503) (#2418) ([356e86b](https://github.com/atlanhq/application-sdk/commit/356e86b))
- add P-series rules P026/P027/P028 (BLDX-1499/1500/1501) (#2417) ([ab88dbe](https://github.com/atlanhq/application-sdk/commit/ab88dbe))
- add E019 ExceptionTextInContractField (BLDX-1498) (#2405) ([978137d](https://github.com/atlanhq/application-sdk/commit/978137d))
- add K-series contract-toolkit conformance rules (BLDX-1479) (#2424) ([1ce6be1](https://github.com/atlanhq/application-sdk/commit/1ce6be1))
- enforce correct asset-mapper usage (pyatlan_v9, serialization, typed returns) (#2385) ([11a4f2b](https://github.com/atlanhq/application-sdk/commit/11a4f2b))
- app-name alignment gate P025 (#2386) ([564d260](https://github.com/atlanhq/application-sdk/commit/564d260))
- flag legacy transformer usage via B001, steer apps to asset-mapper (BLDX-1399) (#2382) ([49b9fa4](https://github.com/atlanhq/application-sdk/commit/49b9fa4))
- async/determinism workflow checks P020-P024 (#2377) ([3717f24](https://github.com/atlanhq/application-sdk/commit/3717f24))
- client-seam gate P019 — no raw HTTP to Atlan (BLDX-1430) (#2375) ([7a23c92](https://github.com/atlanhq/application-sdk/commit/7a23c92))

### Bug fixes

- add pull-requests: read for private repos; fix gen-contract-ledger outfile default (#2414) ([fec743c](https://github.com/atlanhq/application-sdk/commit/fec743c))

### Other changes

- chore(deps): lock file maintenance (#2435) ([9c3bc82](https://github.com/atlanhq/application-sdk/commit/9c3bc82))
- chore(deps): lock file maintenance (#2434) ([84c688f](https://github.com/atlanhq/application-sdk/commit/84c688f))
- chore(deps): lock file maintenance (#2422) ([38b4d33](https://github.com/atlanhq/application-sdk/commit/38b4d33))
- chore(deps): lock file maintenance (#2421) ([ecd98a6](https://github.com/atlanhq/application-sdk/commit/ecd98a6))
- chore(deps): lock file maintenance (#2420) ([f6f5949](https://github.com/atlanhq/application-sdk/commit/f6f5949))
- chore(deps): lock file maintenance (#2413) ([1c45527](https://github.com/atlanhq/application-sdk/commit/1c45527))
- chore(deps): lock file maintenance (#2410) ([24df019](https://github.com/atlanhq/application-sdk/commit/24df019))
- chore(deps): lock file maintenance (#2402) ([1ec4f4a](https://github.com/atlanhq/application-sdk/commit/1ec4f4a))
- chore(deps): lock file maintenance (#2388) ([f5fd836](https://github.com/atlanhq/application-sdk/commit/f5fd836))
- chore(deps): lock file maintenance (#2384) ([f4c14a9](https://github.com/atlanhq/application-sdk/commit/f4c14a9))
- chore(deps): lock file maintenance (#2376) ([8062a7f](https://github.com/atlanhq/application-sdk/commit/8062a7f))
- chore(deps): lock file maintenance (#2371) ([711fc7a](https://github.com/atlanhq/application-sdk/commit/711fc7a))

## [0.8.0] - 2026-06-25

### Features

- P017/P018 entrypoint-conformance rules (BLDX-1411) (#2355) ([8342bc6](https://github.com/atlanhq/application-sdk/commit/8342bc6))
- additive-only contract gate B005/B006 (BLDX-1425) (#2350) ([225c8ed](https://github.com/atlanhq/application-sdk/commit/225c8ed))

### Bug fixes

- ignore action SHA pins in C002 drift comparison (#2358) ([1224379](https://github.com/atlanhq/application-sdk/commit/1224379))
- make %-style log args lazily evaluated (#2353) ([4fcc98b](https://github.com/atlanhq/application-sdk/commit/4fcc98b))

### Other changes

- chore(deps): lock file maintenance (#2363) ([4f8b0a1](https://github.com/atlanhq/application-sdk/commit/4f8b0a1))
- chore(deps): lock file maintenance (#2360) ([fdf1e27](https://github.com/atlanhq/application-sdk/commit/fdf1e27))
- chore(deps): lock file maintenance (#2342) ([6a2e7f3](https://github.com/atlanhq/application-sdk/commit/6a2e7f3))
- chore(deps): lock file maintenance (#2340) ([e1b98d1](https://github.com/atlanhq/application-sdk/commit/e1b98d1))

## [0.7.0] - 2026-06-25

### Features

- add P016 EntryPointContractCodeDrift rule (BLDX-1425) (#2339) ([a5c8f2a](https://github.com/atlanhq/application-sdk/commit/a5c8f2a))
- remove daft entirely, replace with pyarrow/orjson/duckdb (#2300) ([41f32e1](https://github.com/atlanhq/application-sdk/commit/41f32e1))
- P013/P014/P015 typed-contract boundary rules (BLDX-1413) (#2336) ([300efb7](https://github.com/atlanhq/application-sdk/commit/300efb7))
- Renovate fleet dashboard data feed (BLDX-1468) (#2289) ([9d3826c](https://github.com/atlanhq/application-sdk/commit/9d3826c))

### Bug fixes

- tolerate regenerate-contract override in C002 drift (#2323) ([55802cd](https://github.com/atlanhq/application-sdk/commit/55802cd))
- resolve ARG-based FROM base image in I001 check (#2324) ([6118510](https://github.com/atlanhq/application-sdk/commit/6118510))
- update conformance dashboard on every push to main (#2292) ([e6e32ef](https://github.com/atlanhq/application-sdk/commit/e6e32ef))

### Other changes

- chore(deps): lock file maintenance (#2337) ([c41c57a](https://github.com/atlanhq/application-sdk/commit/c41c57a))
- chore(deps): lock file maintenance (#2332) ([94de56b](https://github.com/atlanhq/application-sdk/commit/94de56b))
- chore(deps): lock file maintenance (#2296) ([fabafa1](https://github.com/atlanhq/application-sdk/commit/fabafa1))
- chore(deps): lock file maintenance (#2291) ([d767fa7](https://github.com/atlanhq/application-sdk/commit/d767fa7))
- chore(deps): lock file maintenance (#2284) ([90825e1](https://github.com/atlanhq/application-sdk/commit/90825e1))

## [0.6.0] - 2026-06-20

### Features

- add I-series Dockerfile conformance rules (I001–I005) (#2256) ([aff34a3](https://github.com/atlanhq/application-sdk/commit/aff34a3))
- orchestration-seam rules P004-P007 (BLDX-1417) (#2255) ([392922d](https://github.com/atlanhq/application-sdk/commit/392922d))
- add D003 rule to warn about unused dependencies (BLDX-1462) (#2253) ([138ffc2](https://github.com/atlanhq/application-sdk/commit/138ffc2))
- add T001 rule for integration test marking (#2224) ([be1af6e](https://github.com/atlanhq/application-sdk/commit/be1af6e))

### Bug fixes

- correct detect and test commands in remediate prose (#2246) ([9808adc](https://github.com/atlanhq/application-sdk/commit/9808adc))

### Other changes

- chore(deps): lock file maintenance (#2262) ([0534b42](https://github.com/atlanhq/application-sdk/commit/0534b42))
- chore(deps): lock file maintenance (#2259) ([4be04ef](https://github.com/atlanhq/application-sdk/commit/4be04ef))
- chore(deps): lock file maintenance (#2251) ([e6d04c2](https://github.com/atlanhq/application-sdk/commit/e6d04c2))
- chore(deps): lock file maintenance (#2243) ([79eed5d](https://github.com/atlanhq/application-sdk/commit/79eed5d))
- chore(deps): lock file maintenance (#2236) ([68e1083](https://github.com/atlanhq/application-sdk/commit/68e1083))

## [0.5.0] - 2026-06-19

### Features

- L-series AST checker for logging anti-patterns (BLDX-1437) (#2221) ([c887557](https://github.com/atlanhq/application-sdk/commit/c887557))
- rule scope (sdk/app/both) + wire D-series CI (#2216) ([85d7296](https://github.com/atlanhq/application-sdk/commit/85d7296))
- add C003 GitignoreMissingEntry check (BLDX-1452) (#2209) ([44f8344](https://github.com/atlanhq/application-sdk/commit/44f8344))

### Bug fixes

- decouple SARIF upload from gate to fix Security tab errors (#2219) ([a7b0ac3](https://github.com/atlanhq/application-sdk/commit/a7b0ac3))
- use conformance suite version in rule since fields (#2210) ([737e67b](https://github.com/atlanhq/application-sdk/commit/737e67b))
- use ORG_PAT_GITHUB for bot-pushes on renovate branches (#2200) ([d7418bf](https://github.com/atlanhq/application-sdk/commit/d7418bf))

### Other changes

- chore(deps): lock file maintenance (#2228) ([1bd8864](https://github.com/atlanhq/application-sdk/commit/1bd8864))
- chore(deps): lock file maintenance (#2215) ([c1ea14b](https://github.com/atlanhq/application-sdk/commit/c1ea14b))
- chore(deps): lock file maintenance (#2199) ([1a2cdac](https://github.com/atlanhq/application-sdk/commit/1a2cdac))

## [0.4.0] - 2026-06-18

### Features

- rule rationale field + L-series surgery + P/O catalog wiring (#2191) ([08be5ab](https://github.com/atlanhq/application-sdk/commit/08be5ab))
- add P003 ErrorCodePrefixMismatch (BLDX-1431) (#2175) ([bd67c52](https://github.com/atlanhq/application-sdk/commit/bd67c52))
- D001/D002 pyproject.toml conformance against the SDK contract (BLDX-1410) (#2182) ([c605d4a](https://github.com/atlanhq/application-sdk/commit/c605d4a))
- P002 CategoryFieldOverride — enforce immutable FailureCategory taxonomy (BLDX-1432) (#2174) ([b557098](https://github.com/atlanhq/application-sdk/commit/b557098))
- smarter bootstrap with auto-detection and renovate.json scaffold (#2184) ([dc864d5](https://github.com/atlanhq/application-sdk/commit/dc864d5))
- add P-series prescriptions and O-series optimizations (P001 unbounded contracts, O001 stdlib json) (#2162) ([8850269](https://github.com/atlanhq/application-sdk/commit/8850269))

## [0.3.0] - 2026-06-16

### Features

- clean up GitHub check names across tests-reusable + conformance-reusable (#2172) ([cf6b362](https://github.com/atlanhq/application-sdk/commit/cf6b362))
- tests-reusable.yaml + services-script hook + tests.yaml scaffold (#2170) ([72f070b](https://github.com/atlanhq/application-sdk/commit/72f070b))
- bake 16 standard CI shims + C002 drift check (#2155) ([5b01f76](https://github.com/atlanhq/application-sdk/commit/5b01f76))

## [0.2.0] - 2026-06-15

### Features

- extract conformance suite to standalone publishable package (#2138) ([595d0e8](https://github.com/atlanhq/application-sdk/commit/595d0e8))

