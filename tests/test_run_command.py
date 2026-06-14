import subprocess
import pytest
import kill_preemptable_jobs as kjp


class TestRunCommandTimeout:
    def test_raises_on_timeout(self, mocker):
        mocker.patch(
            "kill_preemptable_jobs.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["squeue"], timeout=30),
        )
        with pytest.raises(kjp.SlurmCommandError, match="timed out"):
            kjp.run_command(["squeue", "-o", "%all"])


class TestRunCommandFailure:
    def test_raises_on_called_process_error(self, mocker):
        mocker.patch(
            "kill_preemptable_jobs.subprocess.run",
            side_effect=subprocess.CalledProcessError(
                returncode=1, cmd=["squeue"], stderr="permission denied"
            ),
        )
        with pytest.raises(kjp.SlurmCommandError, match="permission denied"):
            kjp.run_command(["squeue", "-o", "%all"])

    def test_raises_on_file_not_found(self, mocker):
        mocker.patch(
            "kill_preemptable_jobs.subprocess.run",
            side_effect=FileNotFoundError("squeue: no such file"),
        )
        with pytest.raises(kjp.SlurmCommandError, match="not found"):
            kjp.run_command(["squeue", "-o", "%all"])

    def test_returns_empty_string_on_success_with_no_output(self, mocker):
        mock_result = mocker.MagicMock()
        mock_result.stdout = ""
        mocker.patch("kill_preemptable_jobs.subprocess.run", return_value=mock_result)
        result = kjp.run_command(["squeue", "-o", "%all"])
        assert result == ""

    def test_returns_output_on_success(self, mocker):
        mock_result = mocker.MagicMock()
        mock_result.stdout = "JOBID ACCOUNT\n123 shared:user@milano\n"
        mocker.patch("kill_preemptable_jobs.subprocess.run", return_value=mock_result)
        result = kjp.run_command(["squeue", "-o", "%all"])
        assert "123" in result


class TestRunCommandPassesTimeout:
    def test_timeout_passed_to_subprocess(self, mocker):
        mock_result = mocker.MagicMock()
        mock_result.stdout = "ok"
        mock_run = mocker.patch(
            "kill_preemptable_jobs.subprocess.run", return_value=mock_result
        )
        kjp.run_command(["squeue"])
        _, kwargs = mock_run.call_args
        assert "timeout" in kwargs
        assert kwargs["timeout"] > 0


class TestRunOnceSlurmError:
    def test_run_once_survives_slurm_command_error(self, mocker):
        mocker.patch(
            "kill_preemptable_jobs.get_pending_jobs_with_assocgrpnodelimit",
            side_effect=kjp.SlurmCommandError("squeue timed out after 30s"),
        )
        # Should not raise — daemon must survive a failed iteration
        kjp.run_once(
            dry_run=True,
            verbose=0,
            disable_exclusive_processing=True,
            disable_grpnodelimit_processing=False,
            max_jobs_to_terminate=10,
        )
