# Contributing

Thanks for your interest in this project. We appreciate contributions.

You can raise issues and make suggestions, and we will try to look at them. A good issue description helps, so the change can then be added with AI. We do not accept pull requests.

This is a side project, so the fastest way to get a change is to fork the repository and iterate yourself. If you want to point to your implementation, include a link to it.

## Tests

The service is a Rust binary. The tests stay in Python and talk to that binary over HTTP. From the repository root:

```bash
cargo build
python3 -m unittest discover -s tests -v
```

That runs the fast checks, the fixture tests against `docs/demo`, the fake-evcc integration, and the seeded evcc plus optimizer integration. The last one needs Docker and pulls the images pinned in `tests/pins.env`.

GitHub Actions runs the same suite on pushes to `main`, on version tags, and on pull requests. Image publishing is a second job in `.github/workflows/ci.yml` and waits for those tests. A version tag or pull request publishes an image only if the tests pass. Pushes to `main` run the tests and do not publish an image.

To bump the pinned evcc or optimizer image, follow the notes in `tests/pins.env`.

## Releases

To publish a release, set `VERSION`, then publish a GitHub release whose tag is that version with a `v` prefix.

Images are published only for version tags and for pull requests, and only after the CI tests pass. A version tag publishes `latest`, the version, `major.minor`, and `sha-<commit>`. A pull request publishes `pr-<number>` and `sha-<commit>`, without `latest` or a semantic version. Pushes to `main` do not build an image.
