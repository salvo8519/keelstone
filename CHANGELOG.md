# Changelog

All notable changes to Keelstone. Generated from Conventional Commits; do not edit by hand.
## [0.1.0] - 2026-12-07

### Added

- **template**: Assemble the template from the two upstream sources
- **skills**: Install the official skills of the components
- **tenancy**: Enforce organization isolation with row level security
- **frontend**: Connect the official React frontend to the Keelson API
- **api-keys**: Per-organization API keys with scopes, rotation and audit
- **i18n**: English and Italian across API, emails and interface (M3)
- **observability**: White-label Scalar reference, JSON logs, tracing (M4)
- **docs**: Documentation site with pipeline in generated projects
- **api**: Versioned OpenAPI contract with drift and breaking-change checks
- **security**: Security pipeline and agent skills supply chain
- **auth**: OpenID Connect single sign-on and CI workload identity
- **ops**: Self-documenting Makefile, local production rehearsal, Compose fixes
- **storage**: S3-compatible object storage for documents, Garage in Compose
- **template**: One project version, bumped with make, shown in the interface
- **outbox**: Deliver account e-mails through a transactional outbox (#15)
- **kubernetes**: Ship baseline network policies and valid object names (#41)

### Fixed

- **security**: Adversarial review, vector tenancy and segregation of knowledge bases
- **security**: Argon2id passwords, log redaction and data encryption keys
- **security**: Browser session in HttpOnly cookies with CSRF checks
- **security**: Refuse single sign-on linking to accounts that can be taken over
- **security**: Close privilege changes left open by row level security
- **security**: Refuse placeholder secrets when deployed, quote the login password
- **security**: Registration cannot create a platform administrator
- **security**: Avatars stay inside their owner's folder
- **audit**: Record API key refusals outside the rolled-back request
- **teams**: Let the unique index decide organization slugs
- **security**: Workload credentials follow their trust as configured now
- **security**: Channel webhooks fail closed, record limits of disabled options
- **security**: Check the model, effort and quota of every agent turn
- **security**: Knowledge base writes need write access, everywhere
- **security**: Harden deployment, CI and the supply chain
- **security**: End sessions on credential changes and harden sign-in
- **security**: Bind the single sign-on code to the browser
- **kubernetes**: Require a Redis password, record two disabled upstream risks
- **security**: Close open chats whose session has ended
- **security**: Hide password hashes from the application login
- **security**: Close the turn and API key bypasses found by the second review
- **security**: Keep personal knowledge base content private, clean up after deletes
- **security**: Build the log trap canaries at run time
- **security**: Refuse weak deployed secrets, follow workload trusts, widen secret names
- **security**: Close the review gaps of weak secrets and secret names
- **security**: Rotate refresh tokens, confirm e-mail changes, end stale impersonations
- **security**: Bind e-mail links to the address, re-authenticate account changes
- **compose**: Require a Qdrant API key in production (#20)
- **frontend**: Add the sign-in link page and keep link refusals visible (#26)
- **accounts**: Delete accounts in two phases, request then purge (#29)
- **invitations**: Keep the invitation token out of the acceptance flow's addresses (#31)
- **compose**: Publish the ports of the local stacks on loopback only (#33)
- **auth**: Keep session tokens out of browser response bodies (#39)
- **users**: Define the user role enum once (#40)
- **organizations**: Delete an organization with all its data, or nothing (#42)
- **invitations**: Keep the invitation token out of routes, responses and the database (#43)
- **compose**: Give each production container only the secrets it uses (#44)
- **config**: Stop refusing generated access key ids by chance (#45)
- **frontend**: Keep the screens on the organization they show, and fix the admin list (#51)
- **template**: Defects found by the first end-to-end run of the release (#53)
- **template**: Choose the model at run time with every agent framework (#56)

### Performance

- **audit**: Find the audit entries about an account through indexes (#46)

### Changed

- Rename the template from Keelson to Keelstone

### Documentation

- Bilingual documentation site and README
- **readme**: Lead with the problems Keelson solves
- **security**: ISO 27001 and SOC 2 controls map with evidence
- **readme**: Review by a panel of readers
- **template**: Describe the React frontend that is generated
- **tenancy**: State that the database boundary is membership
- **agents**: Require reusable UI components styled through theme tokens
- **readme**: Stamp the Italian README after the name history was removed (#30)
- **readme**: State what the template provides for personal data (#32)
- **release**: Align the documentation, the READMEs and the visual identity for the release (#49)
- **readme**: Add screenshots and a tour of a generated project (#52)
- **readme**: State the value proposition on the first screen (#55)
- **readme**: Open with a branded header and the platform showcase
- **readme**: Shorten the provider and framework badges for narrow screens

### Build and CI

- **process**: Agent instructions, roles, skills and GitLab pipeline
- **security**: Show where gitleaks findings are, with the secret still redacted
- **security**: Ignore one gitleaks false positive by its fingerprint
- **security**: Stop quoting the ignored text in .gitleaksignore
- **deps**: Update the frontend dependencies and ruff (#7)
- **deps-dev**: Bump @biomejs/biome from 2.6.8 to 2.6.9 in /template/frontend (#34)
- **deps-dev**: Bump @types/react from 19.3.0 to 19.3.3 in /template/frontend (#35)
- **deps-dev**: Bump @playwright/test from 1.64.1 to 1.65.1 in /template/frontend (#36)
- **deps-dev**: Bump @types/node from 26.6.6 to 26.6.11 in /template/frontend (#37)
- **deps**: Bump lucide-react from 1.79.0 to 1.84.0 in /template/frontend (#38)
- **deps**: Align the dependencies for the release (#48)

### Maintenance

- **repo**: Licence, notices and community files
- **template**: Render matrix, end-to-end suite and process checks
- **github**: Host Keelson on GitHub, default generated CI to GitHub Actions
- **skills**: Pin the Trail of Bits security review skills for maintainers
- **template**: Mutation testing of the security-critical modules
- **tests**: Wrap the expected Kubernetes secrets
- **e2e**: Run the Playwright suite in CI against the stack with Mailpit (#47)

