.PHONY: help sync test clean build publish dry-run _release patch minor major

help:
	@echo "pwtop Makefile targets:"
	@echo "  make sync      Sync virtualenv & dev dependencies"
	@echo "  make test      Run unit test suite"
	@echo "  make build     Clean dist/ and build sdist + wheel"
	@echo "  make publish   Upload dist/* to PyPI via uv publish"
	@echo "  make dry-run   Preview patch version bump without modifying files"
	@echo "  make patch     Test -> bump patch (commit + tag) -> build -> upload PyPI -> push"
	@echo "  make minor     Test -> bump minor (commit + tag) -> build -> upload PyPI -> push"
	@echo "  make major     Test -> bump major (commit + tag) -> build -> upload PyPI -> push"
	@echo "  make clean     Remove build artifacts"

sync:
	uv sync

test:
	uv run python -m unittest discover -s tests -v

clean:
	rm -rf dist build *.egg-info src/*.egg-info

build: clean
	uv build

publish:
	uv publish

dry-run:
	uv run bump-my-version bump --dry-run --verbose patch

_release: test
	uv run bump-my-version bump $(PART)
	$(MAKE) build
	$(MAKE) publish
	@if git remote | grep -q .; then git push && git push --tags; else echo "No git remote configured; skipping git push."; fi

patch:
	@$(MAKE) _release PART=patch

minor:
	@$(MAKE) _release PART=minor

major:
	@$(MAKE) _release PART=major
