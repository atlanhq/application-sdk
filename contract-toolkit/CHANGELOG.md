# Changelog

All notable changes to this project are documented here.

Release notes are generated from [conventional commit](https://www.conventionalcommits.org/)
messages. Every merge to `main` that touches `contract-toolkit/` files auto-creates or
updates a release PR — see `.github/workflows/contract-toolkit-release.yml`.

## [1.5.0] - 2026-12-31

### Features

- run the whole contract generate step from the SDK [FND-6590] (#5844) ([00e2f95](https://github.com/atlanhq/application-sdk/commit/00e2f95))

### Bug fixes

- keep an app-defined extract node first in the DAG [FND-6508] (#5841) ([7beff7a](https://github.com/atlanhq/application-sdk/commit/7beff7a))

## [1.4.0] - 2026-12-24

### Features

- drop the QI and lineage node args their apps no longer read (#5813) ([308fdef](https://github.com/atlanhq/application-sdk/commit/308fdef))

### Other changes

- chore(deps): update ruff to v0.17.8 (#5752) ([a8ae610](https://github.com/atlanhq/application-sdk/commit/a8ae610))

## [1.3.0] - 2026-12-18

### Features

- setup-form widgets apps hand-splice today [FND-6511] (#5729) ([a78ddc8](https://github.com/atlanhq/application-sdk/commit/a78ddc8))
- conditional credential fields and shared extra-section layout [FND-6510] (#5728) ([d8e1d63](https://github.com/atlanhq/application-sdk/commit/d8e1d63))
- multi-select connection type and append-only lineage publish arg [FND-6512] (#5726) ([28a7779](https://github.com/atlanhq/application-sdk/commit/28a7779))
- trigger min interval, connectorType default, credential logo and auth-help fix [FND-6509] (#5725) ([f349be9](https://github.com/atlanhq/application-sdk/commit/f349be9))
- emit a bundle entrypoint's _input.py to an importable directory [FND-6454] (#5703) ([b720ee7](https://github.com/atlanhq/application-sdk/commit/b720ee7))

### Other changes

- refactor(json): migrate SDK and conformance to msgspec.json [FND-6467] (#5717) ([7fe6c24](https://github.com/atlanhq/application-sdk/commit/7fe6c24))

## [1.2.0] - 2026-12-15

### Features

- derive every name from the marketplace name and tiles, with outliers declared in one legacy block [FND-6322] (#5692) ([5d71d0d](https://github.com/atlanhq/application-sdk/commit/5d71d0d))
- runtime = "handler" declares an HTTP-only app; K004 keys on it [FND-6353] (#5702) ([e215209](https://github.com/atlanhq/application-sdk/commit/e215209))

### Bug fixes

- document one generate task, the one the SDK checks run [FND-6455] (#5704) ([8450650](https://github.com/atlanhq/application-sdk/commit/8450650))

## [1.1.0] - 2026-12-10

### Features

- name a bundle entrypoint's required DAG nodes when it has no extract or publish step [FND-6219] (#5574) ([5a2e199](https://github.com/atlanhq/application-sdk/commit/5a2e199))

### Bug fixes

- choose _input.py imports from field declarations, not help text [FND-6166] (#5550) ([484f1bb](https://github.com/atlanhq/application-sdk/commit/484f1bb))
- refuse widget keys Python cannot name and escape help-text docstrings [FND-6165] (#5545) ([0991040](https://github.com/atlanhq/application-sdk/commit/0991040))

## [1.0.0] - 2026-12-09

### Breaking changes

- remove the legacy modules and emitEntrypoints [FND-5564] (#5460) ([40435af](https://github.com/atlanhq/application-sdk/commit/40435af))

## [0.41.0] - 2026-12-08

### Features

- add a typed ConnectionTreeSelector widget [FND-5550] (#5209) ([8962430](https://github.com/atlanhq/application-sdk/commit/8962430))
- warn at eval time on legacy modules and emitEntrypoints [FND-5547] (#5203) ([d51370e](https://github.com/atlanhq/application-sdk/commit/d51370e))

### Bug fixes

- replace emitEntrypoints = false with the generated entrypoints block [FND-5552] (#5202) ([200e5b0](https://github.com/atlanhq/application-sdk/commit/200e5b0))

## [0.40.0] - 2026-12-01

### Breaking changes

- make packageId and marketplaceCard independent tile controls (#5276) ([fc7c797](https://github.com/atlanhq/application-sdk/commit/fc7c797))

### Bug fixes

- make CLAUDE.md the one agent guide with a generated AGENTS.md pointer, state each command and prerequisite once [FND-4273] (#5168) ([898c3a8](https://github.com/atlanhq/application-sdk/commit/898c3a8))

### Other changes

- refactor(structure): split storage/ops.py, templates/sql_app.py and testing/e2e/base.py under 1,200 lines [FND-4267] (#5190) ([081aa3a](https://github.com/atlanhq/application-sdk/commit/081aa3a))

## [0.39.2] - 2026-11-26

### Bug fixes

- delete migrate-to-native, fix a dead link, symlink duplicated skills, test skill paths [FND-4697] (#5108) ([acddc4a](https://github.com/atlanhq/application-sdk/commit/acddc4a))

### Other changes

- refactor(release): one release train for conformance and contract-toolkit, __version__ from package metadata [FND-4672] (#5146) ([dc4c5f7](https://github.com/atlanhq/application-sdk/commit/dc4c5f7))

## [0.39.1] - 2026-11-23

### Bug fixes

- add DAGSTER connector type, bump pyatlan to 11.8 [FND-5350] (#5050) ([148fe08](https://github.com/atlanhq/application-sdk/commit/148fe08))
- log the JSON error in the generated stringMap validator [FND-5342] (#5039) ([39b912b](https://github.com/atlanhq/application-sdk/commit/39b912b))

## [0.39.0] - 2026-11-22

### Features

- e2eOverrides on single-entrypoint apps + connectionType/connectionCategory (FND-1643) (#4938) ([f9a967e](https://github.com/atlanhq/application-sdk/commit/f9a967e))
- add pyatlan's missing connector types and check Connectors.pkl against pyatlan [FND-4933] (#4946) ([a5b4b7b](https://github.com/atlanhq/application-sdk/commit/a5b4b7b))

### Bug fixes

- type a string-map ConditionalInput as dict[str, str] [CONNECT-4241] (#5017) ([cd59e78](https://github.com/atlanhq/application-sdk/commit/cd59e78))
- stop claiming system caller nodes are synced into src/system/ [FND-4936] (#4945) ([d5f3512](https://github.com/atlanhq/application-sdk/commit/d5f3512))
- guard the e2e and artifact names App.pkl copies from the SDK [FND-4934] (#4937) ([b3ba0dd](https://github.com/atlanhq/application-sdk/commit/b3ba0dd))

## [0.38.1] - 2026-11-17

### Bug fixes

- move check-invariants.sh cases to pkl facts and delete the script [FND-4938] (#4934) ([4ee4b86](https://github.com/atlanhq/application-sdk/commit/4ee4b86))
- type DateInput and FileUploader e2e substitutions to match _input.py [FND-4935] (#4928) ([6fc4a36](https://github.com/atlanhq/application-sdk/commit/6fc4a36))
- rewrite the PKL guide around App.pkl and point toolkit AGENTS.md at CLAUDE.md [FND-4932] (#4926) ([63300b9](https://github.com/atlanhq/application-sdk/commit/63300b9))

### Other changes

- refactor(contract-toolkit): remove dead release template, deprecate resolveInputs, raise minPklVersion to the tested pin [FND-4939] (#4933) ([9d875cd](https://github.com/atlanhq/application-sdk/commit/9d875cd))

## [0.38.0] - 2026-11-12

### Features

- support schedules and events triggers on system apps (#4866) ([d029a84](https://github.com/atlanhq/application-sdk/commit/d029a84))

## [0.37.2] - 2026-11-11

### Bug fixes

- default deploy.dapr.secretstore to the app's credentials and flag credential apps without it (K030) [FND-4871] (#4848) ([8d4d4e5](https://github.com/atlanhq/application-sdk/commit/8d4d4e5))
- delete orphaned AgentConfig.pkl and CI-check App.pkl's SDK names [FND-4694] (#4839) ([67f6797](https://github.com/atlanhq/application-sdk/commit/67f6797))

## [0.37.1] - 2026-11-09

### Bug fixes

- mark PyFormat wrapLine and normalizeQuotes const for pkl 0.33 (#4804) ([1a64990](https://github.com/atlanhq/application-sdk/commit/1a64990))

## [0.37.0] - 2026-11-06

### Features

- add placeholderText to the 9 widgets the frontend renders a placeholder for [FND-4758] (#4797) ([e56a532](https://github.com/atlanhq/application-sdk/commit/e56a532))
- let a CredentialConfig override the auto-hidden single-option auth radio [FND-4757] (#4796) ([803e8e7](https://github.com/atlanhq/application-sdk/commit/803e8e7))
- let a contract emit additional and legacy-shaped credential configs [FND-4755] (#4794) ([ceff3a7](https://github.com/atlanhq/application-sdk/commit/ceff3a7))
- express Automation Engine activity nodes in the manifest DAG [FND-4754] (#4793) ([468e2b1](https://github.com/atlanhq/application-sdk/commit/468e2b1))

### Bug fixes

- end generated Python with exactly one newline [FND-4737] (#4785) ([db39a43](https://github.com/atlanhq/application-sdk/commit/db39a43))
- require the deployment object store and fail startup with a named config error (#4780) ([d95a018](https://github.com/atlanhq/application-sdk/commit/d95a018))

## [0.36.1] - 2026-11-04

### Bug fixes

- emit ruff-stable Python so generated files match what apps commit [FND-4703] (#4760) ([c8a7ec2](https://github.com/atlanhq/application-sdk/commit/c8a7ec2))
- make the recommended generate wiring pass certify [FND-4701] (#4753) ([aa01c83](https://github.com/atlanhq/application-sdk/commit/aa01c83))
- remove unused Python package renderers; drop daft leftovers and record the golden base policy [FND-4258] (#4748) ([37f6a6e](https://github.com/atlanhq/application-sdk/commit/37f6a6e))

## [0.36.0] - 2026-11-01

### Features

- add tags to NativeAppBundle and sync atlan.yaml tags to the marketplace on publish (#4632) ([42717c4](https://github.com/atlanhq/application-sdk/commit/42717c4))

## [0.35.0] - 2026-10-19

### Features

- support multi-entrypoint system apps (system bundles), with CI-synced caller nodes (#4472) ([feca6f5](https://github.com/atlanhq/application-sdk/commit/feca6f5))

## [0.34.0] - 2026-10-14

### Features

- FND-3733 TreeSelectionExtractionInput for tree-picker filters (#4349) ([a678fce](https://github.com/atlanhq/application-sdk/commit/a678fce))

### Bug fixes

- deprecate QI input args the app no longer accepts (#4350) ([a3d8481](https://github.com/atlanhq/application-sdk/commit/a3d8481))

## [0.33.0] - 2026-10-09

### Features

- first-class system apps: no card, typed inputs, SystemAppE2ETest base, generated caller contract (#4262) ([cc86087](https://github.com/atlanhq/application-sdk/commit/cc86087))

### Other changes

- ci(contract-toolkit): format generated Python identically in every regeneration path (#4260) ([63c50db](https://github.com/atlanhq/application-sdk/commit/63c50db))

## [0.32.0] - 2026-10-08

### Features

- FND-3521 add TreeSelection, a payload-safe type for tree-widget selections (#4241) ([01cd774](https://github.com/atlanhq/application-sdk/commit/01cd774))

## [0.31.0] - 2026-10-07

### Features

- fill out TagsInput settings (#4220) ([a9122d3](https://github.com/atlanhq/application-sdk/commit/a9122d3))

## [0.30.0] - 2026-10-07

### Features

- add placeholderText to TagsInput (#4215) ([f756182](https://github.com/atlanhq/application-sdk/commit/f756182))

## [0.29.0] - 2026-10-05

### Features

- declare an app's warmup on the SageV2 widget (#4162) ([9d4301b](https://github.com/atlanhq/application-sdk/commit/9d4301b))
- FND-3140 unique entrypoint contract class names and conformance K027 (#4102) ([1eb754a](https://github.com/atlanhq/application-sdk/commit/1eb754a))

## [0.28.0] - 2026-10-02

### Features

- render streaming dispatch config for the micro-batch shell (#4025) ([1b9d27c](https://github.com/atlanhq/application-sdk/commit/1b9d27c))

### Bug fixes

- keep metadataTemplateKey on an apitree ConditionalInput [FND-3199] (#4118) ([deef931](https://github.com/atlanhq/application-sdk/commit/deef931))
- FND-2984 honour anyOfRequiredFields in the JDBC url group anyOf (#3992) ([4bdf7ad](https://github.com/atlanhq/application-sdk/commit/4bdf7ad))

## [0.27.0] - 2026-09-25

### Features

- add Entrypoint.e2eOverrides for bundle e2e harness identity (#3986) ([7fb9f91](https://github.com/atlanhq/application-sdk/commit/7fb9f91))

## [0.26.0] - 2026-09-14

### Breaking changes

- generate a multiSelect DropDown default from a structured defaultSelection (#3771) ([3e2e590](https://github.com/atlanhq/application-sdk/commit/3e2e590))

## [0.25.2] - 2026-09-09

### Bug fixes

- make the pkl pin one readable value so a local eval predicts CI (#3726) ([8532754](https://github.com/atlanhq/application-sdk/commit/8532754))

## [0.25.1] - 2026-09-08

### Bug fixes

- sanitize leading underscores in generated Python field names (#3701) ([c749ac8](https://github.com/atlanhq/application-sdk/commit/c749ac8))

### Other changes

- ci(contract-toolkit): warn when regeneration would drop an app's own post-processing (#3691) ([8ef12b6](https://github.com/atlanhq/application-sdk/commit/8ef12b6))

## [0.25.0] - 2026-09-07

### Features

- FND-1776 typed ZeroOutSpec on PublishNode (#3690) ([71c3337](https://github.com/atlanhq/application-sdk/commit/71c3337))

### Bug fixes

- emit extraction_method alongside agent_json (P029) (#3633) ([3e1b634](https://github.com/atlanhq/application-sdk/commit/3e1b634))

### Other changes

- ci(config-validator): validate workerPools against infra ceilings (ARUN-1041) (#3595) ([fd37081](https://github.com/atlanhq/application-sdk/commit/fd37081))

## [0.24.0] - 2026-09-02

### Features

- register qlik-sense-enterprise-windows connector type (#3615) ([5b65d6b](https://github.com/atlanhq/application-sdk/commit/5b65d6b))
- optional transformed_nondata_prefix on the publish node (#3594) ([c4a0959](https://github.com/atlanhq/application-sdk/commit/c4a0959))

## [0.23.0] - 2026-08-25

### Features

- accept legacy Temporal workflow types as inbound-only aliases (#3132) ([bd90391](https://github.com/atlanhq/application-sdk/commit/bd90391))
- declare artifact schemas for data hand-offs (FND-685) (#3386) ([14f9506](https://github.com/atlanhq/application-sdk/commit/14f9506))
- support multi-entrypoint apps across the e2e and integration tiers (#3286) ([3af3bba](https://github.com/atlanhq/application-sdk/commit/3af3bba))

## [0.22.1] - 2026-08-20

### Bug fixes

- pin the B006 ledger remedy to the checker's own version (FND-607) (#3284) ([88a2419](https://github.com/atlanhq/application-sdk/commit/88a2419))

## [0.22.0] - 2026-08-18

### Features

- render triggers.events filter_rules (DISTR-502) (#2965) ([c52af19](https://github.com/atlanhq/application-sdk/commit/c52af19))
- add typed object-row Repeater widget (#3256) ([29e3d26](https://github.com/atlanhq/application-sdk/commit/29e3d26))

## [0.21.1] - 2026-08-12

### Bug fixes

- gate single-parent dependsOn on parent success (FND-261) (#3140) ([7485c3b](https://github.com/atlanhq/application-sdk/commit/7485c3b))

## [0.21.0] - 2026-08-11

### Features

- emit ui.isDelimitedBySemicolons from AdvancedJDBCUrlGroup (#3125) ([ef94732](https://github.com/atlanhq/application-sdk/commit/ef94732))

## [0.20.0] - 2026-08-07

### Features

- worker-side sdr:* workflows (typed contracts) for heracles-native dispatch (#2914) ([b3059cd](https://github.com/atlanhq/application-sdk/commit/b3059cd))

## [0.19.2] - 2026-07-31

### Bug fixes

- resolve log app_name per-entrypoint from workflow input (#2951) ([1f2b24c](https://github.com/atlanhq/application-sdk/commit/1f2b24c))

## [0.19.1] - 2026-07-23

### Bug fixes

- render triggers.events (app-declared event triggers) (DISTR-844) (#2768) ([7ea8ccf](https://github.com/atlanhq/application-sdk/commit/7ea8ccf))

## [0.19.0] - 2026-07-21

### Features

- add ValidationRule.trigger; re-export ValidationRule from Credential.pkl (#2749) ([c424342](https://github.com/atlanhq/application-sdk/commit/c424342))
- source Credential.pkl widgets from Widgets.pkl (#2744) ([fddb6a4](https://github.com/atlanhq/application-sdk/commit/fddb6a4))

### Bug fixes

- emit connector type on the ConnectionCreator widget (#2802) ([4853e49](https://github.com/atlanhq/application-sdk/commit/4853e49))

## [0.18.2] - 2026-07-15

### Bug fixes

- generated JSON coercion uses orjson and logs its fallback (#2720) ([2e9288e](https://github.com/atlanhq/application-sdk/commit/2e9288e))

## [0.18.1] - 2026-07-10

### Bug fixes

- default non-publish node timeout to 1 day (#2622) ([a448f6a](https://github.com/atlanhq/application-sdk/commit/a448f6a))
- remediate error-handling, logging, and optimization findings (#2573) ([460d7f2](https://github.com/atlanhq/application-sdk/commit/460d7f2))

## [0.18.0] - 2026-07-06

### Features

- render triggers.schedules into manifest.json (DISTR-815) (#2381) ([47de99b](https://github.com/atlanhq/application-sdk/commit/47de99b))
- route/card split, pools map, pool task routing (BLDX-1342, BLDX-1375, BLDX-1382) (#2351) ([b0c780b](https://github.com/atlanhq/application-sdk/commit/b0c780b))

### Other changes

- ci(contract-toolkit): stop hardcoding ruff --select F401 in generated-file cleanup (#2497) ([dfb5b4c](https://github.com/atlanhq/application-sdk/commit/dfb5b4c))

## [0.17.0] - 2026-07-03

### Features

- emit marketplace metadata from app.pkl into atlan.yaml (BLDX-1451) (#2401) ([8a0b1ff](https://github.com/atlanhq/application-sdk/commit/8a0b1ff))
- additive-only contract gate B005/B006 (BLDX-1425) (#2350) ([225c8ed](https://github.com/atlanhq/application-sdk/commit/225c8ed))

### Bug fixes

- bake NativeApp manifest app_name from contract name (#2478) ([1bac756](https://github.com/atlanhq/application-sdk/commit/1bac756))
- correct appName for QueryIntelligenceNode and LineageNode (#2461) ([4904e7e](https://github.com/atlanhq/application-sdk/commit/4904e7e))
- include agent-json in app's manifest.json (#2312) ([7dd679c](https://github.com/atlanhq/application-sdk/commit/7dd679c))

### Other changes

- ci(renovate-pkl-sync): format all generated *.py, not just _input.py (#2346) ([a4e474d](https://github.com/atlanhq/application-sdk/commit/a4e474d))

## [0.16.0] - 2026-06-25

### Features

- add WidgetValidation property to TextInput and TextBoxInput (#2286) ([12b72d3](https://github.com/atlanhq/application-sdk/commit/12b72d3))

### Bug fixes

- close App.pkl parity gaps for CredentialInput placeholder, argoPackageNames, workflowTypeOverride (#2313) ([ffae058](https://github.com/atlanhq/application-sdk/commit/ffae058))

## [0.15.0] - 2026-06-24

### Features

- add e2eCredentialMode + widen ConditionalInput Literal for agent e2e (#2299) ([51995b2](https://github.com/atlanhq/application-sdk/commit/51995b2))

## [0.14.2] - 2026-06-22

### Bug fixes

- bake manifest app_name from contract name; drop runtime placeholder (#2271) ([b78ce51](https://github.com/atlanhq/application-sdk/commit/b78ce51))

## [0.14.1] - 2026-06-18

### Bug fixes

- allow 10-day timeout cap (#2223) ([4b88b9b](https://github.com/atlanhq/application-sdk/commit/4b88b9b))

## [0.14.0] - 2026-06-17

### Features

- emit marketplace metadata in atlan.yaml (#2187) ([982e2b9](https://github.com/atlanhq/application-sdk/commit/982e2b9))

## [0.13.0] - 2026-06-16

### Features

- default selfDeployedRuntime to true (#2173) ([efaca08](https://github.com/atlanhq/application-sdk/commit/efaca08))
- make `connectionEntity` argument optional in `publish` (#2159) ([a28a849](https://github.com/atlanhq/application-sdk/commit/a28a849))

## [0.12.0] - 2026-06-11

### Features

- notification node fires on completion + rename notifyOnFailure → notifications (#2011) ([8c44d82](https://github.com/atlanhq/application-sdk/commit/8c44d82))

### Bug fixes

- normalize APITree filters in extraction inputs (#2024) ([cbc7777](https://github.com/atlanhq/application-sdk/commit/cbc7777))
- bump default publish node timeout 24h→72h (#2072) ([90e23fe](https://github.com/atlanhq/application-sdk/commit/90e23fe))

## [0.11.1] - 2026-06-08

### Bug fixes

- hide JDBC merge-target auth panes (#2014) ([c290a98](https://github.com/atlanhq/application-sdk/commit/c290a98))

## [0.11.0] - 2026-06-05

### Features

- add experimental run-failure notification node (ARUN-619) (#1988) ([b64ef49](https://github.com/atlanhq/application-sdk/commit/b64ef49))
- support credential file upload widgets (#1997) ([fec1937](https://github.com/atlanhq/application-sdk/commit/fec1937))
- codegen _e2e_base.py, _e2e_credential.py, _e2e_substitutions.py (#1980) ([0e70b7b](https://github.com/atlanhq/application-sdk/commit/0e70b7b))

### Bug fixes

- preserve in-pipeline position for extraNodes publish override (#1993) ([f1eda93](https://github.com/atlanhq/application-sdk/commit/f1eda93))

## [0.10.5] - 2026-06-03

### Bug fixes

- update QI contract (#1971) ([a6345f6](https://github.com/atlanhq/application-sdk/commit/a6345f6))
- emit lint-clean generated input contracts (#1967) ([c1dcdde](https://github.com/atlanhq/application-sdk/commit/c1dcdde))

## [0.10.4] - 2026-05-29

### Bug fixes

- corrects generated output for credentials (#1928) ([17da250](https://github.com/atlanhq/application-sdk/commit/17da250))

## [0.10.3] - 2026-05-28

### Bug fixes

- support credential checkbox and auto-derive auth-type hidden (#1873) ([944c290](https://github.com/atlanhq/application-sdk/commit/944c290))

## [0.10.2] - 2026-05-27

### Bug fixes

- add current_state_enabled + current_state_via_app_enabled to PublishNode and PublishStep (#1866) ([318af06](https://github.com/atlanhq/application-sdk/commit/318af06))

## [0.10.1] - 2026-05-22

### Bug fixes

- default connection cache to true/false for PublishNode/LineagePublishNode (#1850) ([dd49f65](https://github.com/atlanhq/application-sdk/commit/dd49f65))
- default splitDeployment and keda.enabled to true (#1837) ([772fa4c](https://github.com/atlanhq/application-sdk/commit/772fa4c))

## [0.10.0] - 2026-05-21

### Features

- Consolidate to single `App.pkl` template; legacy modules (`NativeApp.pkl`, `NativeAppBundle.pkl`, `Renderers.pkl`) retained as frozen reference material ([#1814](https://github.com/atlanhq/application-sdk/pull/1814))

### Bug fixes

- Read `.default` uniformly in `getInputPyField` so optional fields with explicit defaults render correctly in generated `_input.py` ([#1803](https://github.com/atlanhq/application-sdk/pull/1803))

## [0.9.5] - 2026-05-07

### Features

- Widen QueryIntelligenceNode ignoreOrphans/indirectLineage to Boolean|String? (#60) ([#60](https://github.com/atlanhq/app-contract-toolkit/pull/60))

## [0.9.4] - 2026-05-06

### Breaking changes

- Remove QueryIntelligenceNode per-workflow QI args (#59) ([#59](https://github.com/atlanhq/app-contract-toolkit/pull/59))

## [0.9.3] - 2026-05-04

### Bug fixes

- Omit popularity lake provider by default (#58) ([#58](https://github.com/atlanhq/app-contract-toolkit/pull/58))

## [0.9.2] - 2026-05-01

### Bug fixes

- Align apitree object defaults with input validation (#55) ([#55](https://github.com/atlanhq/app-contract-toolkit/pull/55))

### Documentation

- Add toolkit feature workflow skill (#54) ([#54](https://github.com/atlanhq/app-contract-toolkit/pull/54))

### Features

- Increase startToCloseTimeoutSeconds limit to 72h (#56) ([#56](https://github.com/atlanhq/app-contract-toolkit/pull/56))

## [0.9.1] - 2026-04-30

### Bug fixes

- Prefer enable-tags for tag pipeline default (#52) ([#52](https://github.com/atlanhq/app-contract-toolkit/pull/52))
- Format GitHub release notes (#41) ([#41](https://github.com/atlanhq/app-contract-toolkit/pull/41))
- Trigger pages build after release publish (#40) ([#40](https://github.com/atlanhq/app-contract-toolkit/pull/40))

### Documentation

- Update make-contract toolkit guidance (#42) ([#42](https://github.com/atlanhq/app-contract-toolkit/pull/42))

### Features

- Add built-in node error handling knobs (#51) ([#51](https://github.com/atlanhq/app-contract-toolkit/pull/51))
- Add FieldSpec rows UI hint (#50) ([#50](https://github.com/atlanhq/app-contract-toolkit/pull/50))
- Add tag pipeline publish defaults (#49) ([#49](https://github.com/atlanhq/app-contract-toolkit/pull/49))
- Allow built-in activity display name overrides (#48) ([#48](https://github.com/atlanhq/app-contract-toolkit/pull/48))
- Make lineage storage args optional (#47) ([#47](https://github.com/atlanhq/app-contract-toolkit/pull/47))

## [0.9.0] - 2026-04-27

### Bug fixes

- Emit connection ref flag only under ui (#38) ([#38](https://github.com/atlanhq/app-contract-toolkit/pull/38))
- Default native manifest args to top-level

### Documentation

- Refresh agent guides and contract skills (#39) ([#39](https://github.com/atlanhq/app-contract-toolkit/pull/39))

### Features

- **(NativeApp)** Generate AppInputContract extending ExtractionInput (#35) ([#35](https://github.com/atlanhq/app-contract-toolkit/pull/35))
- Add connection ref input widget (#37) ([#37](https://github.com/atlanhq/app-contract-toolkit/pull/37))
- Add popularity DAG node template (#36) ([#36](https://github.com/atlanhq/app-contract-toolkit/pull/36))
- Add multi-entrypoint bundle contracts (#34) ([#34](https://github.com/atlanhq/app-contract-toolkit/pull/34))
- Add Power BI widget support HYP-765 (#32) ([#32](https://github.com/atlanhq/app-contract-toolkit/pull/32))
- Accept Config.UIElement inside AuthOption.extraFields via NamedWidget (#25) ([#25](https://github.com/atlanhq/app-contract-toolkit/pull/25))
- Add publish input and executor controls (#31) ([#31](https://github.com/atlanhq/app-contract-toolkit/pull/31))
- Add explicit dependency conditions (#30) ([#30](https://github.com/atlanhq/app-contract-toolkit/pull/30))
- Add lineage publish node (#29) ([#29](https://github.com/atlanhq/app-contract-toolkit/pull/29))

## [0.7.1] - 2026-04-24

### Features

- **(NativeApp)** AdvancedJDBCUrlGroup credential primitive + manual-only releases (#28) ([#28](https://github.com/atlanhq/app-contract-toolkit/pull/28))

## [0.7.0] - 2026-04-23

### Features

- Add query intelligence node and credential config controls (#27) ([#27](https://github.com/atlanhq/app-contract-toolkit/pull/27))

## [0.6.0] - 2026-04-22

### Bug fixes

- Extract release body from CHANGELOG.md instead of --latest

### Features

- **(NativeApp)** Promote DAGNode.dependsOn to multi-parent fan-in (#26) ([#26](https://github.com/atlanhq/app-contract-toolkit/pull/26))

## [0.5.0] - 2026-04-22

### CI & tooling

- Grant pull-requests:read to the release job (#24) ([#24](https://github.com/atlanhq/app-contract-toolkit/pull/24))
- Add grouped release notes + CHANGELOG.md via git-cliff (#23) ([#23](https://github.com/atlanhq/app-contract-toolkit/pull/23))

### Features

- Add widget features for Fivetran AE integration (HYP-724) (#22) ([#22](https://github.com/atlanhq/app-contract-toolkit/pull/22))

## [0.4.1] - 2026-04-21

### Bug fixes

- Emit snake_case keys in manifest JSON instead of kebab-case (#21) ([#21](https://github.com/atlanhq/app-contract-toolkit/pull/21))

### Chores

- Rewrite contract-review skill and add post-PR self-review rule

## [0.4.0] - 2026-04-20

### CI & tooling

- Add workflow_dispatch + idempotent bump to release workflow
- Pull SDK from main branch for import test

### Chores

- Restructure contract-review skill and sync AGENTS.md

### Documentation

- Revert SAP_S4_HANA/SAP_ECC category to erp

### Features

- Add compound-filter conditional credentials (#19) ([#19](https://github.com/atlanhq/app-contract-toolkit/pull/19))

## [0.3.14] - 2026-04-20

### CI & tooling

- Add PR validation workflow and fix release versioning (#15) ([#15](https://github.com/atlanhq/app-contract-toolkit/pull/15))

### Chores

- Add contract-review skill (#17) ([#17](https://github.com/atlanhq/app-contract-toolkit/pull/17))
- Add CODEOWNERS requiring maintainer review on all PRs

### Features

- Add SAP S/4 HANA connector with conditional credential fields

## [0.3.13] - 2026-04-14

### HYP-311

- Multi-manifest support — taskQueuePrefix, workflowType auto-kebab, ConditionalInput fix (#14) ([#14](https://github.com/atlanhq/app-contract-toolkit/pull/14))

## [0.3.12] - 2026-04-13

### Features

- Add error_handling support to DAGNode (#12) ([#12](https://github.com/atlanhq/app-contract-toolkit/pull/12))

## [0.3.11] - 2026-04-09

### Bug fixes

- Emit default at property level for BooleanInput (#11) ([#11](https://github.com/atlanhq/app-contract-toolkit/pull/11))

## [0.3.10] - 2026-04-06

### Features

- Add InputRepeater, Evaluate widgets and field-level attributes [APP-1229] (#9) ([#9](https://github.com/atlanhq/app-contract-toolkit/pull/9))

## [0.3.9] - 2026-04-02

### Features

- Support conditional widget switching and fix AgentSelector default key

## [0.3.8] - 2026-03-31

### Features

- Expose app_name, app_id, argo_workflow_slug in manifest extract and publish nodes

## [0.3.7] - 2026-03-31

### Features

- Expose app_name, app_id, argo_workflow_slug in manifest extract node (#7) ([#7](https://github.com/atlanhq/app-contract-toolkit/pull/7))

## [0.3.6] - 2026-03-27

### Bug fixes

- Rename generated output from input.py to _input.py

## [0.3.5] - 2026-03-27

### Features

- Auto-emit allow_unbounded_fields for SDK v3 payload safety

## [0.3.4] - 2026-03-25

### Bug fixes

- Hoist topLevelFormFields out of mapping block to fix Pkl scope bug

## [0.3.3] - 2026-03-25

### Features

- Add flatManifestArgs flag to emit all params top-level in manifest args

## [0.3.2] - 2026-03-25

### Bug fixes

- Gate publish node on hasPublishStep, rename hasLoader

## [0.3.1] - 2026-03-24

### Chores

- Synced main

### Other changes

- Rename hasPublishApp to usePublishApp

## [0.2.11] - 2026-03-24

### Chores

- Remove dead import, stale output dir, update docs

## [0.2.10] - 2026-03-24

### Chores

- Regenerate example input.py files for Pydantic BaseModel

### Features

- Add databaseExcludePatterns to Config.SqlTree
- Make hasPublishApp default to true (opt-out instead of opt-in)

## [0.2.9] - 2026-03-23

### Bug fixes

- Convert hyphens to underscores in generated Python field names

## [0.2.8] - 2026-03-23

### Features

- Add monte-carlo example exercising isHidden, connectionCategories, APITree.desc

## [0.2.7] - 2026-03-23

### Bug fixes

- Add connectionCategories to Widget class, add trino example

## [0.2.6] - 2026-03-23

### Features

- Add FieldSpec.isHidden, ConnectionSelector.connectionCategories, APITree.desc

## [0.2.5] - 2026-03-23

### Documentation

- Update reference with latest version discovery and fix textarea widget mapping

## [0.2.4] - 2026-03-23

### Bug fixes

- Map textarea FieldType to correct frontend widget name

## [0.2.3] - 2026-03-23

### Bug fixes

- Move TextInput default value to property level
- Remove atlan- prefix from workflowConfigName default

### CI & tooling

- Merge version bump into release workflow
- Fix release workflow artifact loss and add auto version bump
- Switch package distribution to GitHub Pages
- Add GitHub Actions workflow for PKL package releases

### Documentation

- Improve documentation site layout and usability
- Add comprehensive reference documentation

### Features

- Generate Input.py dataclass from app contract

### Other changes

- Migrate generated Input class from dataclass to Pydantic BaseModel
- Replace hasLoader with hasPublishApp and slim down publish fields
- Fix generated Input class to always use AppInputContract name

## [0.2.0] - 2026-03-12

### Bug fixes

- App contract missing properties

### Documentation

- Add AGENTS.md
- Rewrite README and CLAUDE.md for native app contract system

### Features

- Package v0.2.0 for PKL registry distribution
- FieldSpec-based credential model aligned with SDK credential system
- Add PublishNode, remove includePublishNode flag
- Add NativeApp.pkl for temporal-native app contracts
