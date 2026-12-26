# Contributing

Thanks for your interest in this project.

This is a side project by Marc. He will try to maintain it and react to issues. Please open a good issue if something is wrong or missing. Otherwise, feel free to fork it.

## Releases

To publish a release, set `VERSION`, then publish a GitHub release whose tag is that version with a `v` prefix.

Images are published only for version tags and for pull requests. A version tag publishes `latest`, the version, `major.minor`, and `sha-<commit>`. A pull request publishes `pr-<number>` and `sha-<commit>`, without `latest` or a semantic version. Pushes to `main` do not build an image.
