.PHONY: help sync test clean build publish dry-run _release patch minor major

help:
	@echo "pwtop Makefile targets:"
	@echo "  make sync      Sync virtualenv & dev dependencies"
	@echo "  make test      Run unit test suite"
	@echo "  make build     Clean dist/ and build sdist + wheel locally"
	@echo "  make publish   Upload dist/* to PyPI manually via uv publish"
	@echo "  make dry-run   Preview patch version bump without modifying files"
	@echo "  make patch     Test -> bump patch (commit + tag) -> push (triggers GitHub Actions PyPI release)"
	@echo "  make minor     Test -> bump minor (commit + tag) -> push (triggers GitHub Actions PyPI release)"
	@echo "  make major     Test -> bump major (commit + tag) -> push (triggers GitHub Actions PyPI release)"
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
	git push && git push --tags

patch:
	@$(MAKE) _release PART=patch

minor:
	@$(MAKE) _release PART=minor

major:
	@$(MAKE) _release PART=major
