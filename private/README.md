# Private only

This folder never goes to the public repo. It holds Yami's real campaign configs (a backup of ~/Campaigns/*/campaign.json) and the blocklist of personal words.

- Private repo (this one, everything): https://github.com/Alkaboom/campaign-poster-private
- Public repo (clean, open source): https://github.com/Alkaboom/campaign-poster

Workflow: make changes here, commit and push to origin as normal. To update the public version run `private/publish-public.sh "what changed"`. It copies the code without `private/`, refuses to publish if any blocklist word appears, and pushes one commit to the public repo.

No cookies, browser profiles, passwords or tokens go in either repo.
