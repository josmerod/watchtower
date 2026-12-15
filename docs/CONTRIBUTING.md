# Contributing to Watchtower

Thank you for your interest in contributing to Watchtower! This guide will help you get started with contributing to the project.

`AGENTS.md` at the root of the repository is the source of truth for the commands and the conventions; where this guide and it disagree, `AGENTS.md` wins.

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [Getting Started](#getting-started)
- [Development Workflow](#development-workflow)
- [Code Standards](#code-standards)
- [Testing Requirements](#testing-requirements)
- [Submitting Changes](#submitting-changes)
- [Documentation](#documentation)
- [Community](#community)

## Code of Conduct

This project adopts the [Contributor Covenant](../CODE_OF_CONDUCT.md), version 2.1. By participating, you are expected to uphold it. Report unacceptable behavior through the contact the code of conduct names.

## Getting Started

### Prerequisites

- Python 3.11.5 or higher
- Git
- UV package manager
- Basic knowledge of Python, ETL concepts, and web scraping

### Development Setup

1. **Fork the Repository**

```bash
# Fork on GitHub, then clone your fork
git clone https://github.com/YOUR_USERNAME/watchtower.git
cd watchtower
```

2. **Set Up Development Environment**

```bash
# Install UV (if not installed)
curl -LsSf https://astral.sh/uv/install.sh | sh  # Linux/macOS
# or
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"  # Windows

# Install dependencies (includes the dev tools: ruff, pytest, mypy, pre-commit)
uv sync

# Install Playwright browsers
uv run playwright install
```

3. **Install the Pre-commit Hooks** (mandatory)

```bash
uv run pre-commit install --hook-type pre-commit --hook-type pre-push
```

Both hook types are required, and neither is ever bypassed: `git commit --no-verify` and `git push --no-verify` are forbidden. The commit stage runs the basic `pre-commit-hooks` (whitespace, file endings, syntax checks), ruff (lint and format), codespell, shellcheck and detect-secrets. The push stage runs the full test suite when the push touches code: about 2 minutes on an idle machine, several times that on a shared one. A push that touches only documents skips it. Over SSH, GitHub can drop an idle connection before a long run ends, and the push then fails after a green run; keep the session alive with `git config --local core.sshCommand "ssh -o ServerAliveInterval=30"`, or push over HTTPS.

4. **Create a Branch**

```bash
git checkout -b feat/your-feature-name
# or
git checkout -b fix/issue-number-description
```

## Development Workflow

### Branch Naming

Branch off `main` with one of these prefixes:

- `feat/feature-name` - New features
- `fix/issue-number-description` - Bug fixes
- `chore/description` - Maintenance tasks
- `docs/description` - Documentation updates

### Commit Messages

Follow the [Conventional Commits](https://www.conventionalcommits.org/) specification:

```
<type>(<scope>): <subject>

<body>

<footer>
```

**Types** (the ten of the specification this repository uses, plus `revert`):
- `feat`: New feature
- `fix`: Bug fix
- `docs`: Documentation changes
- `test`: Test additions or modifications
- `refactor`: Code refactoring
- `perf`: A performance improvement
- `style`: Formatting, whitespace, naming — no change of meaning
- `build`: The build system or the dependencies (`uv.lock`, `pyproject.toml`)
- `ci`: CI configuration
- `chore`: Maintenance tasks
- `revert`: Reverts an earlier commit (its body names it)

`deps:`, `quality:` and `infra:` appear in the history and are not used again: `build`, `refactor`/`test` and `ci`/`chore` say the same (T-311). The history is not rewritten.

The subject is imperative and at most 50 characters long. Commits are small and focused; name the task of `docs/TASK_BOARD.md` the work belongs to in the body.

**Examples**:

```bash
feat(etl): add GitHub trending repositories ETL

Implements a new ETL pipeline for fetching trending GitHub repositories
with filtering by language and time period.

Closes #123
```

```bash
fix(watchers): resolve state persistence issue

Fixed a bug where watcher state was not properly persisted when
encountering network errors.

Fixes #456
```

## Code Standards

### Python Style

Ruff is the only linter and the only formatter (`[tool.ruff]` in `pyproject.toml`): do not reintroduce black or flake8. `Tests/` is excluded from ruff.

**Key Guidelines**:
- Maximum line length: 210 characters
- Use 4 spaces for indentation (no tabs)
- Use snake_case for functions and variables
- Use PascalCase for classes
- Use UPPER_CASE for constants

### Type Hints

All functions must include comprehensive type hints, using the modern built-in generics (`list[...]`, `dict[...]`) and `X | None` instead of the `typing` equivalents:

```python
from typing import Any

def process_data(
    items: list[dict[str, Any]],
    filter_key: str | None = None
) -> list[dict[str, Any]]:
    """
    Process and filter data items.

    Args:
        items: List of data items to process
        filter_key: Optional key to filter by

    Returns:
        Processed and filtered list of items
    """
    # Implementation
    pass
```

### Docstrings

Use Google-style docstrings for all public modules, classes, and functions:

```python
def complex_function(param1: str, param2: int) -> dict[str, Any]:
    """
    Brief description of function purpose.

    Longer description providing more context about what this function
    does, how it works, and any important considerations.

    Args:
        param1: Description of first parameter
        param2: Description of second parameter

    Returns:
        Dictionary containing results with keys:
            - key1: Description of key1
            - key2: Description of key2

    Raises:
        ValueError: If param1 is empty
        TypeError: If param2 is negative

    Example:
        >>> result = complex_function("test", 42)
        >>> print(result["key1"])
        'processed_test'
    """
    pass
```

### Code Quality Tools

Before committing, run:

```bash
# Run every hook (ruff lint and format, codespell, shellcheck, detect-secrets)
uv run pre-commit run --all-files

# Format code
uv run ruff format .

# Check the code and the formatting without changing anything
uv run ruff check .
uv run ruff format --check .

# Auto-fix issues
uv run ruff check . --fix

# Type check (advisory: it does not block commits; it is clean today, keep it so)
uv run mypy src
```

## Testing Requirements

### Test Coverage

- All new features must include tests
- Test both common cases and edge cases
- Include integration tests for ETL pipelines
- Never call real external services from unit tests: use fixtures and stubs
- Never read or write the real `data/` or `logs/` of the checkout: fixtures and pytest's `tmp_path` only. `Tests/conftest.py` fails any test that leaves a file there (T-218)
- Tests live under `Tests/`, grouped by area (`unit/`, `etl/`, `api/`, `dashboard/`, ...)
- The only registered pytest markers are `e2e` and `slow`. `--strict-markers` is on, so any other marker is an error.

### Writing Tests

```python
# Tests/etl/test_new_feature.py
import pytest
from src.etl.module import NewFeature

class TestNewFeature:
    @pytest.fixture
    def feature(self):
        """Create feature instance for testing."""
        return NewFeature()

    def test_basic_functionality(self, feature):
        """Test basic feature operation."""
        result = feature.process("input")
        assert result == "expected_output"

    def test_edge_case(self, feature):
        """Test edge case handling."""
        with pytest.raises(ValueError):
            feature.process("")

    @pytest.mark.e2e
    def test_end_to_end(self, feature):
        """Test against a real external service."""
        # End-to-end test code
        pass
```

### Running Tests

```bash
# Run all tests
uv run pytest

# Run specific test file
uv run pytest Tests/etl/test_new_feature.py

# Run with coverage
uv run pytest --cov=src --cov-report=html

# Run only the unit tests
uv run pytest Tests/unit

# Skip the end-to-end tests
uv run pytest -m "not e2e"

# Run with verbose output
uv run pytest -v
```

## Submitting Changes

### Pull Request Process

1. **Ensure All Checks Pass**

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run pre-commit run --all-files
```

`uv run mypy src` is advisory. For anything in the dashboard, look at it in a browser before you call it done, and say at which widths you did.

2. **Update Documentation**

- Update relevant documentation files
- Add docstrings to new code
- Update README.md if adding new features
- Record the work on the task board (`docs/TASK_BOARD.md`); one task is `in-progress` at a time, and closed tasks live in `docs/TASK_BOARD_ARCHIVE.md`. The `task-board` skill (`.agents/skills/task-board/SKILL.md`) has the rules.

3. **Create Pull Request**

- Use a clear, descriptive title in Conventional Commits form
- GitHub pre-fills the description with `.github/pull_request_template.md`: fill it in (what and why, the tasks of `docs/TASK_BOARD.md` it closes, how it was verified)
- Reference related issues (e.g., "Closes #123")
- Include screenshots for UI changes
- Ensure CI checks pass
- The repository is public: no address, hostname or credential in the description, a screenshot or a comment

### Review Process

1. Maintainers will review your PR
2. Address any requested changes
3. Once approved, the PR will be merged

## Documentation

### Documentation Updates

When adding new features or changing behavior:

1. Update relevant documentation in `docs/`
2. Update code examples if needed
3. Update the main README.md
4. Add entries to FAQ.md if appropriate

### Documentation Style

- Use clear, concise language
- Include code examples
- Explain "why" not just "what"
- Keep examples practical and realistic
- Use proper Markdown formatting

## Community

### Getting Help

- **Questions and bug reports**: [GitHub Issues](https://github.com/josmerod/watchtower/issues)
- **Documentation**: [docs/INDEX.md](INDEX.md) lists every document

### Recognition

Contributors are listed on the repository's Contributors page on GitHub.

## Development Principles

### Architecture Principles

1. **Single Responsibility**: Each class/function has one clear purpose
2. **DRY**: Don't Repeat Yourself - abstract common functionality
3. **KISS**: Keep It Simple, Stupid - prefer simplicity over complexity
4. **SOLID Principles**: Follow object-oriented design principles

### Performance Considerations

- Use async/await for I/O-bound operations
- Implement caching where appropriate
- Monitor resource usage in long-running processes

### Security Best Practices

- **The repository is public.** Never write a LAN address, a private hostname or a credential into a tracked file, a commit message, a PR or an issue; use a placeholder such as `<host>`
- Never commit sensitive data (API keys, passwords)
- Use environment variables for secrets
- Validate all external input
- Implement rate limiting for external APIs

## Specific Contribution Areas

### Adding New ETL Pipelines

1. Read a sibling in the target subpackage and copy its style, output path and file name: inherit from `BaseETL` or follow the plain-module style
2. Implement `extract()`, `transform()`, `load()` methods
3. Add Pydantic models for data validation
4. Add a test under `Tests/etl/`
5. Document data source and usage
6. Add the script to `ETL_SCRIPTS` in `run_all_etl_orchestrator.py`; the ETL cycle only runs listed scripts
7. Wire a consumer in the same change (the tab's source list, `NEWS_SOURCES_CONFIG` in `src/services/data_loader.py`, the API) and `SOURCE_FILES` in `src/watchers/data_freshness_watcher.py`: a registered script whose output nothing reads is an invisible source
8. A new data source needs no API key unless the maintainer opts in: RSS feeds and public endpoints first

The `etl-pipeline` skill (`.agents/skills/etl-pipeline/SKILL.md`) is the short procedure; the [ETL Development Guide](technical/ETL_DEVELOPMENT_GUIDE.md) has the background.

### Adding New Watchers

1. Inherit from `BaseWatcher`
2. Implement `extract_value()` and `has_changed()`, its two abstract methods
3. Include error handling and logging
4. Add tests for change detection
5. Document watcher purpose and configuration

The contract is defined in `src/watchers/base_watcher.py`; the existing watchers in `src/watchers/` are working examples. See the [Watchers Guide](technical/WATCHERS_GUIDE.md) for background.

### Dashboard Components

1. Follow Dash component patterns
2. Load data with the helpers in `src/services/data_loader.py`, or with a `BaseRepository` subclass when the tab needs caching (see `docs/REPOSITORY_PATTERN.md`)
3. Single Callback Pattern: one callback per output component, with `prevent_initial_call=True`; the layout draws the default view itself
4. Include error boundaries
5. Ensure mobile responsiveness; components look premium and stay minimalist

The `dashboard-tab` skill (`.agents/skills/dashboard-tab/SKILL.md`) is the short procedure; the [Dashboard Development Guide](technical/DASHBOARD_DEVELOPMENT_GUIDE.md) has the background.

## License

By contributing to Watchtower, you agree that your contributions will be licensed under the Anti 996 License (version 1.0, draft) in [`LICENSE`](../LICENSE).

## Questions?

Don't hesitate to ask questions! We're here to help:
- Open or comment on a [GitHub Issue](https://github.com/josmerod/watchtower/issues)

Thank you for contributing to Watchtower! 🎯
