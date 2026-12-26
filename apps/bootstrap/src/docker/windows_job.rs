//! Keep a timed-out Docker CLI and its Compose plugin in one cancellation scope.
use std::{
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    process::Child,
    ptr,
};
use windows_sys::Win32::System::JobObjects::{
    AssignProcessToJobObject, CreateJobObjectW, TerminateJobObject,
};

pub(super) struct CommandJob(OwnedHandle);

impl CommandJob {
    pub(super) fn attach(child: &Child) -> Option<Self> {
        // An existing restrictive parent job can prohibit assignment. The caller
        // still owns the CLI handle and can stop it directly in that case.
        // SAFETY: a null security descriptor and name create a private, unnamed job.
        let handle = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
        if handle.is_null() {
            return None;
        }
        // SAFETY: a successful CreateJobObjectW returns a new owned kernel handle.
        let job = unsafe { OwnedHandle::from_raw_handle(handle) };
        // SAFETY: both handles stay live for the duration of assignment.
        let assigned = unsafe { AssignProcessToJobObject(job.as_raw_handle(), child.as_raw_handle()) };
        (assigned != 0).then_some(Self(job))
    }

    pub(super) fn terminate(&self) -> bool {
        // SAFETY: this handle belongs exclusively to this invocation. No other
        // Docker client or daemon is added to the job.
        unsafe { TerminateJobObject(self.0.as_raw_handle(), 1) != 0 }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{process::Command, time::Duration};

    #[test]
    fn terminates_only_the_attached_command() {
        let mut child = Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "docker::windows_job::tests::wait_for_cancellation"])
            .env("FACTORIX_TEST_JOB_CHILD", "1")
            .spawn()
            .unwrap();
        let job = CommandJob::attach(&child).expect("assign test command to private job");
        assert!(job.terminate());
        assert_eq!(child.wait().unwrap().code(), Some(1));
    }

    #[test]
    fn wait_for_cancellation() {
        if std::env::var_os("FACTORIX_TEST_JOB_CHILD").is_some() {
            std::thread::sleep(Duration::from_secs(10));
        }
    }
}
