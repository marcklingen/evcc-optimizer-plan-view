# Contributing

Thanks for your interest in this project.

This is a side project by Marc. He does not accept pull requests, but he does accept issues. Please open a good issue description if something is wrong or missing, so it can then be added with AI. Otherwise, feel free to fork the repository. If you want to point to your implementation, include a link to it.

## Releases

To publish a release, set `VERSION`, then publish a GitHub release whose tag is that version with a `v` prefix.

Images are published only for version tags and for pull requests. A version tag publishes `latest`, the version, `major.minor`, and `sha-<commit>`. A pull request publishes `pr-<number>` and `sha-<commit>`, without `latest` or a semantic version. Pushes to `main` do not build an image.
