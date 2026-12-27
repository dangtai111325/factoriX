//! Serial phase notifications, concurrent only with the potentially slow host operation.
use std::{path::Path, sync::mpsc, thread, time::{Duration, Instant}};

pub(super) const IDLE_INTERVAL: Duration = Duration::from_secs(6);
pub(super) const HEARTBEAT_INTERVAL: Duration = Duration::from_secs(6);

pub(super) fn while_busy<T>(
    mut notify: impl FnMut() + Send,
    work: impl FnOnce() -> T,
) -> T {
    during(HEARTBEAT_INTERVAL, &mut notify, work)
}

fn during<T>(
    interval: Duration,
    mut notify: impl FnMut() + Send,
    work: impl FnOnce() -> T,
) -> T {
    thread::scope(|scope| {
        let (stop, stopped) = mpsc::channel::<()>();
        scope.spawn(move || {
            while matches!(stopped.recv_timeout(interval), Err(mpsc::RecvTimeoutError::Timeout)) {
                notify();
            }
        });
        let outcome = work();
        // Dropping the sender also covers early error returns and unwinding. Join the
        // scoped sender before the next phase, so no late heartbeat can overwrite it.
        drop(stop);
        outcome
    })
}

pub(super) fn idle_wait(marker: &Path) {
    let deadline = Instant::now() + IDLE_INTERVAL;
    while marker.is_file() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break;
        }
        thread::sleep(left.min(Duration::from_millis(250)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn sends_independently_but_never_after_transition_or_error() {
        let sent = AtomicUsize::new(0);
        let (tx, rx) = mpsc::channel();
        let outcome: Result<(), &str> = during(
            Duration::from_millis(3),
            || {
                sent.fetch_add(1, Ordering::SeqCst);
                let _ = tx.send(());
            },
            || {
                // The first poll may have lost its reply. It is not a command retry.
                for _ in 0..3 {
                    rx.recv_timeout(Duration::from_secs(3)).unwrap();
                }
                Err("simulated download failure")
            },
        );
        assert_eq!(outcome, Err("simulated download failure"));
        let count = sent.load(Ordering::SeqCst);
        assert!(count >= 3);
        thread::sleep(Duration::from_millis(20));
        assert_eq!(sent.load(Ordering::SeqCst), count);
        assert!(IDLE_INTERVAL.as_secs() > 2);
        assert!(HEARTBEAT_INTERVAL + Duration::from_secs(4) < Duration::from_secs(15));
    }

    #[test]
    #[ignore = "wall-clock stall for the Agent heartbeat lab"]
    fn busy_for_ninety_seconds() {
        let start = Instant::now();
        let mut reports = Vec::new();
        while_busy(
            || {
                reports.push(start.elapsed());
                eprintln!("busy heartbeat at {:.3}s", start.elapsed().as_secs_f64());
            },
            || thread::sleep(Duration::from_secs(90)),
        );
        assert!(reports.len() >= 9);
        reports.insert(0, Duration::ZERO);
        reports.push(start.elapsed());
        assert!(reports.windows(2).all(|pair| pair[1] - pair[0] < Duration::from_secs(15)));
    }
}
