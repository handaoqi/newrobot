# Workspace integration, 2026-11-21

The local changes based on `6d939f6` are integrated with the `origin/main`
baseline `17fa699`.

- Preserve the current NDT initialization, FAST-LIO handoff, and secondary
  correction order while waiting for an existing operator localization command.
- Include automatic dock charging, idle checks, posture callbacks, and systemd
  watchdog notifications from the local Edge changes.
- Include remote development model options and provider-change recovery.
- Retain the local `0074_codex_gpt_6_1_sol_default` migration and the deployed
  cloud `0090_codex_gpt_6_1_sol_default` migration. Join their histories in
  `0091_merge_codex_defaults`, preserving both existing database histories.
- Include the IMU SDK walking tools and their validation documents. These tools
  are invoked manually and are not started by deployment or service startup.

Validation uses `scripts/test_agents.sh`, frontend `npm test` and
`npm run build`, Django monitoring tests, migration consistency checks, and
the ROS workspace build. Physical motion is not part of integration validation.

Runtime configuration, databases, maps, recordings, generated models, build
outputs, local credentials, and backup files remain outside the source commit.
