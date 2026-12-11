from pip._vendor.rich.progress import ProgressSample, Task, TaskID

from pip._internal.cli.progress_bars import _TransferSpeedColumn


def test_transfer_speed_column_in_progress() -> None:
    column = _TransferSpeedColumn()
    task = Task(
        id=TaskID(0),
        description="downloading",
        total=10_000_000,
        completed=5_000_000,
        _get_time=lambda: 10.0,
    )
    task.start_time = 0.0
    task._progress.append(ProgressSample(timestamp=8.0, completed=4_000_000))
    task._progress.append(ProgressSample(timestamp=10.0, completed=1_000_000))

    # While running, shows instantaneous speed (1_000_000 bytes / 2s = 500 kB/s).
    rendered = column.render(task)
    assert rendered.plain == "500.0 kB/s"


def test_transfer_speed_column_finished_shows_average_speed() -> None:
    column = _TransferSpeedColumn()
    task = Task(
        id=TaskID(0),
        description="downloading",
        total=10_000_000,
        completed=10_000_000,
        _get_time=lambda: 2.0,
        finished_time=2.0,
        finished_speed=1_000.0,
    )
    task.start_time = 0.0

    # Once finished, shows average speed (10_000_000 bytes / 2s = 5.0 MB/s),
    # rather than the last instantaneous speed (1.0 kB/s).
    rendered = column.render(task)
    assert rendered.plain == "5.0 MB/s"


def test_transfer_speed_column_finished_zero_elapsed() -> None:
    column = _TransferSpeedColumn()
    task = Task(
        id=TaskID(0),
        description="downloading",
        total=1_000,
        completed=1_000,
        _get_time=lambda: 0.0,
        finished_time=0.0,
    )
    task.start_time = 0.0

    rendered = column.render(task)
    assert rendered.plain == "?"
