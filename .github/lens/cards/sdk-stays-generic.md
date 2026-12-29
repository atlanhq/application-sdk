# sdk-stays-generic: One source's behaviour belongs in its connector
The SDK is the layer every app shares. What only one app or source needs goes in that app, which can extend or override the SDK.
- Flag: a new source-specific error code, message or exception name (`ORA-*`, `DPY-*`, a vendor's numeric code) in a shared classifier, retry list or error mapping. What it means is that connector's call, and it changes how every app fails.
- Flag: a new branch, default, query, type map or constant keyed to one vendor, product, connector or app name in shared code, when a parameter, hook or subclass could let the app supply it.
- Flag: a change that works around one app's bug or misuse, or only softens a failure whose cause is in a connector. Name the connector as the place to fix it, and ask whether a newer release of it already does.
- Existing vendor-specific entries are backlog, not precedent: "the table already lists other sources" does not make a new one fine.
- In the finding, name the app the change belongs in and the SDK hook it would use; if no hook exists, a generic one is the SDK change to make.
- Don't flag: standards and protocols many sources share (SQLSTATE, HTTP status, DBAPI class names, TLS, OAuth); cloud platforms the SDK runs on (AWS, GCP, Azure, Dapr, Temporal); a generic option whose value the app passes in; a mechanism at least two connectors use, when the PR names them; vendor names in comments, docstrings, examples or tests; removing, moving or fixing vendor-specific code that is already there.
- Severity: high for a new source error code or a vendor branch that changes behaviour for other apps; medium otherwise.
