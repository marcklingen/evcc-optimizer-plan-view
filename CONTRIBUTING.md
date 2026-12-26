# Contributing

Thanks for your interest in this project. We appreciate contributions.

You can raise issues and make suggestions, and we will try to look at them. A good issue description helps, so the change can then be added with AI. We do not accept pull requests.

This is a side project, so the fastest way to get a change is to fork the repository and iterate yourself. If you want to point to your implementation, include a link to it.

## Releases

To publish a release, set `VERSION`, then publish a GitHub release whose tag is that version with a `v` prefix.

Images are published only for version tags and for pull requests. A version tag publishes `latest`, the version, `major.minor`, and `sha-<commit>`. A pull request publishes `pr-<number>` and `sha-<commit>`, without `latest` or a semantic version. Pushes to `main` do not build an image.
