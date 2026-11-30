"""Unit tests for loading an in-memory Inspect EvalLog."""

from pathlib import Path

from inspect_ai.log import read_eval_log

from docent.loaders.load_inspect import load_inspect_log, runs_from_file
from docent.samples import get_inspect_fpath


def test_load_inspect_log_matches_file_loader() -> None:
    """load_inspect_log on the shipped sample log gives the same transcripts as runs_from_file."""
    fpath = get_inspect_fpath()
    log = read_eval_log(str(fpath))
    assert log.samples

    runs = load_inspect_log(log)

    with Path(fpath).open("rb") as f:
        _, file_runs = runs_from_file(f, format="eval")
        from_file = {
            (str(run.metadata["sample_id"]), run.metadata["epoch"]): run for run in file_runs
        }
    assert len(runs) == len(log.samples) == len(from_file)
    for run in runs:
        key = (run.metadata["sample_id"], run.metadata["epoch_id"])
        assert run.transcripts[0].messages == from_file[key].transcripts[0].messages
