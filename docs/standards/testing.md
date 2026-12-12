# Testing Guidelines

- The commands that run the tests (unit, coverage, perf, integration) are in [Development Commands](../agents/dev-commands.md#testing), the one place they are written down.

- **Test Framework**
    - Write tests before fixing bugs
    - Keep tests readable and maintainable
    - Test edge cases and error conditions
    - Use pytest as the primary testing framework
    - Use hypothesis for property-based testing
    - All tests must be deterministic
    - Use fixtures for common setup/teardown

- **Test Organization**
    - Unit tests: `tests/unit/`
    - Integration tests: `tests/integration/`
    - End-to-end tests: `tests/e2e/`
    - UI tests (Playwright): `tests/ui/` — mandatory only for the top connectors
      (Snowflake, Databricks, Tableau, DBT and their minors); optional elsewhere
    - Test files should mirror the source structure
    - Test file names should start with `test_`
    - `packages/conformance/tests/` shares helpers through `tests/_helpers.py`
      (`ids`, `active_ids`, `write_py`, `scan_files`, `uv_lock`, `extract_node`,
      `sdk_root`); import from it rather than defining a local copy
    - The SDK's unit tests share doubles through `tests/unit/_doubles.py`
      (`FakeClock`, `StaticHandler`, `SiblingProbe`, `loaded_after_importing`,
      `record_connect_params`, the Temporal `ExecuteInput` / `WorkflowInfo` /
      `ActivityInfo`) and the shipped `application_sdk.testing.mocks`
      (`MockSecretStore`); import from them rather than defining a local copy

- **Connector-App Testing Tiers (Agreed Architecture)**

  For apps built on this SDK, the four tiers above map to a specific bar,
  enforced (at WARN tier today) by the conformance suite's T-series
  (`packages/conformance/conformance/docs/rules/tests.md`):

  - **Unit** — helper functions and activities, method by method. The
    universal floor: every app has one, no exceptions (T010).
  - **Integration** — connects to the real source, runs the app's extract
    only (no system apps). Required for every app; covers most scenario
    variations (auth modes, schema shapes, include/exclude filters) since
    the SDK provides hermetic paths for it (embedded Temporal, testcontainers,
    mocked infra) (T011). For how to write one — the canonical `conftest.py`,
    the ordering rules it encodes, what's normative for credential handling,
    and how the three reference suites differ — see
    [`docs/guides/integration-testing.md`](../guides/integration-testing.md).
  - **End-to-end** — the full pipeline including system apps, in SDR mode
    against a real tenant. Needs only one representative *scenario*, not
    scenario-level coverage (T012) — but that scenario runs against one
    tenant per cloud provider, because the CSP-specific parts of the stack
    (the objectstore binding the configurator emits, blobstorage proxy
    behaviour, Temporal host resolution) are exactly what no other tier
    touches. See `docs/standards/connector-ci-e2e.md#cross-csp-matrix`.
  - **UI** — see above; front-end rendering bugs (lineage display,
    description fields) belong to the front-end team, so one connector
    proving the UI renders is sufficient — the rest validate data via API.

  A scaffold/minimal app with nothing to exercise at the integration or e2e
  tier yet can opt out per-tier in its own `pyproject.toml` (`atlan.yaml` is
  generated from the app's Pkl contract and must not be hand-edited):

  ```toml
  [tool.conformance]
  exempt_test_tiers = ["integration", "e2e"]
  ```

  The conformance suite also checks that tests are *meaningful*, not just
  present — a test that runs without asserting an outcome (`AssertionFreeTest`,
  `EmptyTestBody`, `VacuousAssertion`), a test file pytest silently never
  collects (`UncollectableTestFile`), and a coverage gate that's configured
  but can never fail (`CoverageGateDisabled`) are all flagged. See the T-series
  docs for the full rule catalog and remediation guidance.

- **Example Test Structure**
  ```python
  # DO: Proper test structure
  import pytest
  from hypothesis import given, strategies as st

  class TestUserService:
      """Test suite for UserService."""

      @pytest.fixture
      def user_service(self):
          """Create a UserService instance for testing."""
          return UserService()

      def test_get_user_success(self, user_service):
          """Test successful user retrieval."""
          # Arrange
          user_id = "123"

          # Act
          result = user_service.get_user(user_id)

          # Assert
          assert result is not None
          assert result.id == user_id

      @given(st.text(min_size=1))
      def test_get_user_with_hypothesis(self, user_service, user_id):
          """Test user retrieval with property-based testing."""
          result = user_service.get_user(user_id)
          assert result is not None

      # DON'T: Improper test structure
      def test_get_user(self):  # No docstring
          service = UserService()  # No fixture
          assert service.get_user("123")  # No proper assertion
  ```

- **Test Writing Guidelines**
  - Each test should focus on a single aspect
  - Use descriptive test names
  - Include docstrings for test functions
  - Mock external dependencies
  - Assert the failure you expect, not just that something raised. `pytest.raises(Exception)` is refused by ruff (`B017`), and `pytest.raises(ValueError)`, `OSError` or another broad type with no `match=` by `PT011`. Name the concrete type, or add `match=` with the part of the message that names the cause; for a wrapped failure, also check `.cause` / `__cause__`. Where the message differs by platform (an `OSError` from the OS), assert `errno` instead and mark the line `# noqa: PT011`

- **Mutation smoke: tests that can fail (FND-5484)**
  - Coverage shows a line ran, not that a test would notice it breaking: an argument computed and then not passed, or a test that asserts only a mock's own return value, both count as covered. `.github/scripts/mutation_smoke_seams.json` lists one-line mutations of runtime-critical seams (Temporal client arguments, IAM token arguments, activity dispatch timeouts, redaction branches, storage integrity and path guards). The nightly `mutation-smoke` job in `schedule.yaml` applies each one, runs the entry's unit tests, and fails if any mutation survives.
  - Every entry is must-kill. When one survives, strengthen the test (assert the call arguments, not just the mocked return value); never delete the entry or weaken the mutation to make it pass.
  - When you move or rewrite a listed line, update its `old` text in the same PR. `pytest .github/scripts/tests` (`test_mutation_smoke.py`) checks every entry against the tree, so a stale entry fails on the PR that moved it, not on the next night's run.
  - Each entry's `killed_by` names the pytest node IDs (`path::Class::test`) that kill it. The same PR check fails when one is renamed, deleted, or moved into a file the entry's `tests` no longer cover, which is how splitting a test module used to turn the nightly red (FND-5720). List `tests` as directories or globs (`tests/unit/test_main*.py`) so a split stays covered.
  - To add a seam: an `id`, the `file`, the exact `old` text (with `occurrences` when it appears more than once, as in the worker and combined copies in `main.py`), the `new` text, the narrowest `tests` paths that cover it, the `killed_by` tests that fail under it, and a one-line `why`. Run `uv run poe mutation-smoke --only <id>` and confirm it reports `killed` before adding it.

- **Test Categories**
  - Unit Tests: Test individual components in isolation
  - Integration Tests: Test component interactions
  - End-to-End Tests: Test complete workflows
  - Performance Tests: Test system performance
  - Security Tests: Test security aspects

- **Mocking Guidelines**
  - Use pytest-mock for mocking
  - Mock external services and APIs
  - Mock database operations
  - Mock time-dependent operations
  - Mock random number generation

- **Test Data Management**
  - Keep test data minimal and focused
  - Use factories for complex objects
  - Clean up test data after tests

- **Skipping Tests**
  - An unconditional `@pytest.mark.skip` (decorator, `pytestmark` or `pytest.param(marks=...)`) must name the ticket that lifts it in its reason, e.g. `reason="waits on FND-1234"`. A hook in `tests/conftest.py` fails any test whose skip reason has no ticket key.
  - Prefer fixing or deleting a broken test over skipping it. A skip with no owner becomes permanent.
  - `skipif` is not checked: its condition (a platform, a missing optional dependency) is what makes it temporary.
