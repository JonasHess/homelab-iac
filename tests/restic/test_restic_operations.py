def backed_up(ops):
    """Names of the ResticBackups a `restic backup` call was made for."""
    return [a[a.index("--tag") + 3].removeprefix("crd:") for a in ops.restic_calls if a[0] == "backup"]


def test_backup_of_every_resolvable_volume_succeeds(ops, cluster, tmp_path):
    cluster.add_backup("app-data", tmp_path)

    assert ops.main("backup", "restic/backup=true") == 0
    assert backed_up(ops) == ["app-data"]


def test_backup_fails_when_no_resticbackup_matches(ops):
    # Every deployed app with backup.enabled has a ResticBackup, so an empty result
    # means the CRs or their labels are gone, not that there is nothing to back up.
    assert ops.main("backup", "restic/backup=true") == 1


def test_restore_with_nothing_selected_is_not_an_error(ops):
    # Restore only acts on ResticBackups labelled for it; none is the normal state.
    assert ops.main("restore", "restic/restore=true") == 0


def test_backup_fails_when_a_volume_cannot_be_resolved(ops, cluster, tmp_path):
    cluster.add_backup("app-data", tmp_path)
    cluster.add_backup("unbound", tmp_path, bound=False)

    assert ops.main("backup", "restic/backup=true") == 1


def test_unresolvable_volume_does_not_stop_the_others(ops, cluster, tmp_path):
    cluster.add_backup("unbound", tmp_path, bound=False)
    cluster.add_backup("app-data", tmp_path)

    ops.main("backup", "restic/backup=true")

    assert backed_up(ops) == ["app-data"]


def restic_answers(ops, monkeypatch, cat_config_exit):
    """Let `restic cat config` exit with the given code and every other call succeed."""

    def fake_restic(args, timeout=3600, stream_output=False):
        ops.restic_calls.append(args)
        code = cat_config_exit if args[:2] == ["cat", "config"] else 0
        ops.last_exit_code = code
        stderr = "Load(<config>) failed: internal incident" if code not in (0, 10) else ""
        return code == 0, "[]", stderr

    monkeypatch.setattr(ops, "run_restic_command", fake_restic)


def test_existing_repository_is_not_initialized_again(ops, cluster, tmp_path, monkeypatch):
    cluster.add_backup("app-data", tmp_path)
    restic_answers(ops, monkeypatch, cat_config_exit=0)

    assert ops.main("backup", "restic/backup=true") == 0
    assert ["init"] not in ops.restic_calls


def test_missing_repository_is_initialized(ops, cluster, tmp_path, monkeypatch):
    # restic exits with 10 only when the repository does not exist.
    cluster.add_backup("app-data", tmp_path)
    restic_answers(ops, monkeypatch, cat_config_exit=10)

    assert ops.main("backup", "restic/backup=true") == 0
    assert ["init"] in ops.restic_calls


def test_unreachable_repository_fails_without_init_and_names_the_cause(ops, cluster, tmp_path, monkeypatch, caplog):
    # Any other failure, e.g. the storage backend being down, must not be taken for
    # a missing repository: init cannot fix it, and its error would hide the cause.
    cluster.add_backup("app-data", tmp_path)
    restic_answers(ops, monkeypatch, cat_config_exit=1)

    assert ops.main("backup", "restic/backup=true") == 1
    assert ["init"] not in ops.restic_calls
    assert backed_up(ops) == []
    assert "internal incident" in caplog.text
    assert "Failed to initialize repository" not in caplog.text
