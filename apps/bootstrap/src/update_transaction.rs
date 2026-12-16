//! Pure decision model for app-only OTA.
//!
//! This module performs no I/O and authorizes nothing by itself. Observations
//! represent facts that the Agent must establish independently (enrolled
//! instance/daemon/data-service identity, current maintenance fencing, health,
//! and immutable prior image presence). When `next_phase` differs from the
//! current phase, the executor must durably persist the new phase
//! before performing `action`; `Action::RecordOnly` has no host-side effect.
//! Never expose these decisions as browser-controlled actions.

use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum Phase {
    Staged,
    ReplacementIntent,
    CandidateVerified,
    CommitIntent,
    Committed,
    RollbackIntent,
    RolledBack,
    ManualRecoveryRequired,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Placement {
    Previous,
    Candidate,
    Absent,
    UnknownOrMultiple,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CandidateHealth {
    Healthy,
    Failed,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Writers {
    Fenced,
    MayWriteOrUnknown,
}

/// Future verified facts, deliberately scoped to the pure decision function.
/// A boolean alone does not establish trust outside this model.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Observation {
    /// Enrolled instance/daemon/project/services/data identities and plan match.
    pub identity_matches: bool,
    pub placement: Placement,
    pub candidate_health: CandidateHealth,
    /// Current independently verified maintenance fence; never historical.
    pub writers: Writers,
    /// Immutable previous app image identity verified and retained.
    pub prior_image_available: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    /// Wait without mutating; prerequisites for the current phase are not met yet.
    None,
    /// Persist the new phase only; no runtime mutation follows.
    RecordOnly,
    /// Replace only the owned app container with the verified candidate image.
    ReplaceOnlyApp,
    /// Read-only poll of candidate health; never touches databases or admits writes.
    VerifyCandidate,
    /// Future executor completes target commit before admitting writes; never rolls back.
    FinishCommitForward,
    /// Restore only the verified previous app container; never restores databases.
    RestorePreviousAppOnly,
    Done,
    RequireManualRecovery,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Decision {
    pub next_phase: Phase,
    pub action: Action,
}

fn manual() -> Decision {
    Decision {
        next_phase: Phase::ManualRecoveryRequired,
        action: Action::RequireManualRecovery,
    }
}

fn record(next_phase: Phase) -> Decision {
    Decision {
        next_phase,
        action: Action::RecordOnly,
    }
}

fn act(phase: Phase, action: Action) -> Decision {
    Decision {
        next_phase: phase,
        action,
    }
}

/// Deterministic fail-closed decision for one observed state.
///
/// No branch restores a database snapshot. Once `CommitIntent` is durable the
/// model never selects rollback, even if later observations are failed,
/// absent, unhealthy, unfenced or ambiguous.
pub fn decide(phase: Phase, observed: Observation) -> Decision {
    if phase == Phase::ManualRecoveryRequired {
        return manual();
    }
    if !observed.identity_matches {
        return manual();
    }
    match phase {
        Phase::Staged => match observed.placement {
            Placement::Previous if observed.writers == Writers::Fenced => {
                record(Phase::ReplacementIntent)
            }
            Placement::Previous => act(Phase::Staged, Action::None),
            _ => manual(),
        },
        Phase::ReplacementIntent => {
            if observed.writers != Writers::Fenced {
                return manual();
            }
            match observed.placement {
                Placement::Previous | Placement::Absent => {
                    if observed.candidate_health == CandidateHealth::Failed
                        && observed.prior_image_available
                    {
                        record(Phase::RollbackIntent)
                    } else if observed.candidate_health == CandidateHealth::Failed {
                        manual()
                    } else {
                        act(Phase::ReplacementIntent, Action::ReplaceOnlyApp)
                    }
                }
                Placement::Candidate => match observed.candidate_health {
                    CandidateHealth::Healthy => record(Phase::CandidateVerified),
                    CandidateHealth::Unknown => {
                        act(Phase::ReplacementIntent, Action::VerifyCandidate)
                    }
                    CandidateHealth::Failed if observed.prior_image_available => {
                        record(Phase::RollbackIntent)
                    }
                    CandidateHealth::Failed => manual(),
                },
                Placement::UnknownOrMultiple => manual(),
            }
        }
        Phase::CandidateVerified => {
            if observed.writers != Writers::Fenced {
                return manual();
            }
            match (observed.placement, observed.candidate_health) {
                (Placement::Candidate, CandidateHealth::Healthy) => {
                    record(Phase::CommitIntent)
                }
                (Placement::Candidate, CandidateHealth::Unknown) => {
                    act(Phase::CandidateVerified, Action::VerifyCandidate)
                }
                (Placement::Candidate, CandidateHealth::Failed)
                    if observed.prior_image_available =>
                {
                    record(Phase::RollbackIntent)
                }
                _ => manual(),
            }
        }
        Phase::CommitIntent => {
            match (observed.placement, observed.candidate_health) {
                (Placement::Candidate, CandidateHealth::Healthy) => {
                    act(Phase::CommitIntent, Action::FinishCommitForward)
                }
                _ => manual(),
            }
        }
        Phase::Committed => {
            match (observed.placement, observed.candidate_health) {
                (Placement::Candidate, CandidateHealth::Healthy) => {
                    act(Phase::Committed, Action::Done)
                }
                _ => manual(),
            }
        }
        Phase::RollbackIntent => {
            if observed.writers != Writers::Fenced || !observed.prior_image_available {
                return manual();
            }
            match observed.placement {
                Placement::Previous => record(Phase::RolledBack),
                Placement::Candidate | Placement::Absent => {
                    act(Phase::RollbackIntent, Action::RestorePreviousAppOnly)
                }
                Placement::UnknownOrMultiple => manual(),
            }
        }
        Phase::RolledBack => match observed.placement {
            Placement::Previous => act(Phase::RolledBack, Action::Done),
            _ => manual(),
        },
        Phase::ManualRecoveryRequired => manual(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn base() -> Observation {
        Observation {
            identity_matches: true,
            placement: Placement::Previous,
            candidate_health: CandidateHealth::Unknown,
            writers: Writers::Fenced,
            prior_image_available: true,
        }
    }

    #[test]
    fn straight_line_transaction_persists_each_transition_before_effect() {
        let d = decide(Phase::Staged, base());
        assert_eq!(d, Decision { next_phase: Phase::ReplacementIntent, action: Action::RecordOnly });

        let d = decide(Phase::ReplacementIntent, base());
        assert_eq!(d.action, Action::ReplaceOnlyApp);
        assert_eq!(d.next_phase, Phase::ReplacementIntent);

        let mut obs = base();
        obs.placement = Placement::Candidate;
        obs.candidate_health = CandidateHealth::Unknown;
        assert_eq!(decide(Phase::ReplacementIntent, obs).action, Action::VerifyCandidate);

        obs.candidate_health = CandidateHealth::Healthy;
        let d = decide(Phase::ReplacementIntent, obs);
        assert_eq!(d, Decision { next_phase: Phase::CandidateVerified, action: Action::RecordOnly });
        let d = decide(Phase::CandidateVerified, obs);
        assert_eq!(d, Decision { next_phase: Phase::CommitIntent, action: Action::RecordOnly });

        // The future actuator performs the durable target commit/forward action.
        // A later read-only observation after the durable committed point is Done.
        let mut unfenced = obs;
        unfenced.writers = Writers::MayWriteOrUnknown;
        let d = decide(Phase::CommitIntent, unfenced);
        assert_eq!(d, Decision { next_phase: Phase::CommitIntent, action: Action::FinishCommitForward });
        assert_eq!(decide(Phase::Committed, unfenced).action, Action::Done);
    }

    #[test]
    fn replacement_and_verification_wait_or_replay_safely_on_crash() {
        let mut previous = base();
        previous.candidate_health = CandidateHealth::Unknown;
        previous.writers = Writers::MayWriteOrUnknown;
        let d = decide(Phase::Staged, previous);
        assert_eq!(d, Decision { next_phase: Phase::Staged, action: Action::None });
        let mut unexpected_unfenced = previous;
        unexpected_unfenced.placement = Placement::UnknownOrMultiple;
        assert_eq!(
            decide(Phase::Staged, unexpected_unfenced),
            Decision { next_phase: Phase::ManualRecoveryRequired, action: Action::RequireManualRecovery }
        );

        let d = decide(Phase::ReplacementIntent, base());
        assert_eq!(d.action, Action::ReplaceOnlyApp);
        let mut absent = base();
        absent.placement = Placement::Absent;
        assert_eq!(decide(Phase::ReplacementIntent, absent).action, Action::ReplaceOnlyApp);

        let mut candidate = base();
        candidate.placement = Placement::Candidate;
        candidate.candidate_health = CandidateHealth::Unknown;
        let d = decide(Phase::ReplacementIntent, candidate);
        assert_eq!(d, Decision { next_phase: Phase::ReplacementIntent, action: Action::VerifyCandidate });
        let d = decide(Phase::CandidateVerified, candidate);
        assert_eq!(d, Decision { next_phase: Phase::CandidateVerified, action: Action::VerifyCandidate });

        candidate.candidate_health = CandidateHealth::Healthy;
        let d = decide(Phase::CandidateVerified, candidate);
        assert_eq!(d, Decision { next_phase: Phase::CommitIntent, action: Action::RecordOnly });
    }

    #[test]
    fn precommit_failure_records_rollback_intent_before_restoring_app_only() {
        let mut failed = base();
        failed.placement = Placement::Candidate;
        failed.candidate_health = CandidateHealth::Failed;
        let d = decide(Phase::ReplacementIntent, failed);
        assert_eq!(d, Decision { next_phase: Phase::RollbackIntent, action: Action::RecordOnly });
        let d = decide(Phase::CandidateVerified, failed);
        assert_eq!(d, Decision { next_phase: Phase::RollbackIntent, action: Action::RecordOnly });

        let d = decide(Phase::RollbackIntent, failed);
        assert_eq!(d, Decision { next_phase: Phase::RollbackIntent, action: Action::RestorePreviousAppOnly });
        let mut absent = failed;
        absent.placement = Placement::Absent;
        assert_eq!(decide(Phase::RollbackIntent, absent).action, Action::RestorePreviousAppOnly);

        let d = decide(Phase::RollbackIntent, base());
        assert_eq!(d, Decision { next_phase: Phase::RolledBack, action: Action::RecordOnly });
        let d = decide(Phase::RolledBack, base());
        assert_eq!(d, Decision { next_phase: Phase::RolledBack, action: Action::Done });
    }

    #[test]
    fn replacement_failure_before_candidate_exists_records_rollback_or_manual() {
        let mut failed = base();
        failed.candidate_health = CandidateHealth::Failed;
        assert_eq!(
            decide(Phase::ReplacementIntent, failed),
            Decision { next_phase: Phase::RollbackIntent, action: Action::RecordOnly }
        );
        let mut absent_failed = failed;
        absent_failed.placement = Placement::Absent;
        assert_eq!(
            decide(Phase::ReplacementIntent, absent_failed),
            Decision { next_phase: Phase::RollbackIntent, action: Action::RecordOnly }
        );
        let mut no_prior = failed;
        no_prior.prior_image_available = false;
        assert_eq!(
            decide(Phase::ReplacementIntent, no_prior).action,
            Action::RequireManualRecovery
        );
    }

    #[test]
    fn missing_prior_image_or_fence_or_unexpected_placement_requires_manual_recovery() {
        let mut failed = base();
        failed.placement = Placement::Candidate;
        failed.candidate_health = CandidateHealth::Failed;
        failed.prior_image_available = false;
        assert_eq!(decide(Phase::ReplacementIntent, failed).action, Action::RequireManualRecovery);
        assert_eq!(decide(Phase::CandidateVerified, failed).action, Action::RequireManualRecovery);

        let mut missing_fence = base();
        missing_fence.writers = Writers::MayWriteOrUnknown;
        for phase in [Phase::ReplacementIntent, Phase::CandidateVerified, Phase::RollbackIntent] {
            assert_eq!(decide(phase, missing_fence).action, Action::RequireManualRecovery);
        }
        let mut unknown = base();
        unknown.placement = Placement::UnknownOrMultiple;
        for phase in [Phase::ReplacementIntent, Phase::CandidateVerified, Phase::RollbackIntent] {
            assert_eq!(decide(phase, unknown).action, Action::RequireManualRecovery);
        }
        let mut foreign = base();
        foreign.identity_matches = false;
        for phase in [Phase::Staged, Phase::ReplacementIntent, Phase::CandidateVerified,
                      Phase::CommitIntent, Phase::Committed, Phase::RollbackIntent, Phase::RolledBack] {
            assert_eq!(decide(phase, foreign).action, Action::RequireManualRecovery);
        }
        let mut wrong_in_verify = base();
        wrong_in_verify.placement = Placement::Previous;
        wrong_in_verify.candidate_health = CandidateHealth::Healthy;
        assert_eq!(decide(Phase::CandidateVerified, wrong_in_verify).action, Action::RequireManualRecovery);
        let mut wrong_in_staged = base();
        wrong_in_staged.placement = Placement::Candidate;
        assert_eq!(decide(Phase::Staged, wrong_in_staged).action, Action::RequireManualRecovery);
    }

    #[test]
    fn commit_intent_is_sticky_forward_only_with_no_rollback_branch() {
        for placement in [Placement::Previous, Placement::Candidate, Placement::Absent, Placement::UnknownOrMultiple] {
            for health in [CandidateHealth::Healthy, CandidateHealth::Failed, CandidateHealth::Unknown] {
                for writers in [Writers::Fenced, Writers::MayWriteOrUnknown] {
                    for prior in [false, true] {
                        let obs = Observation {
                            identity_matches: true,
                            placement,
                            candidate_health: health,
                            writers,
                            prior_image_available: prior,
                        };
                        let decision = decide(Phase::CommitIntent, obs);
                        assert_ne!(decision.next_phase, Phase::RollbackIntent);
                        assert_ne!(decision.action, Action::RestorePreviousAppOnly);
                        assert_ne!(decision.action, Action::ReplaceOnlyApp);
                        let expected_forward = placement == Placement::Candidate && health == CandidateHealth::Healthy;
                        if expected_forward {
                            assert_eq!(decision, Decision {
                                next_phase: Phase::CommitIntent,
                                action: Action::FinishCommitForward,
                            });
                        } else {
                            assert_eq!(decision, Decision {
                                next_phase: Phase::ManualRecoveryRequired,
                                action: Action::RequireManualRecovery,
                            });
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn exhaustive_safety_invariants_for_all_observation_combinations() {
        let phases = [
            Phase::Staged, Phase::ReplacementIntent, Phase::CandidateVerified,
            Phase::CommitIntent, Phase::Committed, Phase::RollbackIntent,
            Phase::RolledBack, Phase::ManualRecoveryRequired,
        ];
        let placements = [Placement::Previous, Placement::Candidate, Placement::Absent, Placement::UnknownOrMultiple];
        let healths = [CandidateHealth::Healthy, CandidateHealth::Failed, CandidateHealth::Unknown];
        let writers_set = [Writers::Fenced, Writers::MayWriteOrUnknown];
        for phase in phases {
            for placement in placements {
                for health in healths {
                    for writers in writers_set {
                        for identity in [false, true] {
                            for prior in [false, true] {
                                let obs = Observation {
                                    identity_matches: identity,
                                    placement,
                                    candidate_health: health,
                                    writers,
                                    prior_image_available: prior,
                                };
                                let d = decide(phase, obs);
                                if phase == Phase::ManualRecoveryRequired {
                                    assert_eq!(d, manual());
                                }
                                if d.action == Action::RecordOnly {
                                    assert_ne!(d.next_phase, phase);
                                }
                                if d.action == Action::RestorePreviousAppOnly {
                                    assert_eq!(phase, Phase::RollbackIntent);
                                    assert!(identity && writers == Writers::Fenced && prior);
                                    assert!(matches!(placement, Placement::Candidate | Placement::Absent));
                                    assert_eq!(d.next_phase, Phase::RollbackIntent);
                                }
                                if d.action == Action::ReplaceOnlyApp {
                                    assert_eq!(phase, Phase::ReplacementIntent);
                                    assert!(identity && writers == Writers::Fenced);
                                    assert!(matches!(placement, Placement::Previous | Placement::Absent));
                                    assert_eq!(d.next_phase, Phase::ReplacementIntent);
                                }
                                if d.action == Action::FinishCommitForward {
                                    assert_eq!(phase, Phase::CommitIntent);
                                    assert!(identity && placement == Placement::Candidate && health == CandidateHealth::Healthy);
                                    assert_eq!(d.next_phase, Phase::CommitIntent);
                                }
                                if d.action == Action::VerifyCandidate {
                                    assert!(identity && writers == Writers::Fenced && placement == Placement::Candidate && health == CandidateHealth::Unknown);
                                    assert!(matches!(phase, Phase::ReplacementIntent | Phase::CandidateVerified));
                                    assert_eq!(d.next_phase, phase);
                                }
                                if [Phase::CommitIntent, Phase::Committed, Phase::ManualRecoveryRequired].contains(&phase) {
                                    assert_ne!(d.action, Action::RestorePreviousAppOnly);
                                    assert_ne!(d.action, Action::ReplaceOnlyApp);
                                }
                                if phase == Phase::Committed {
                                    assert!(matches!(d.action, Action::Done | Action::RequireManualRecovery));
                                }
                                if phase == Phase::RollbackIntent && d.action == Action::RestorePreviousAppOnly {
                                    assert!(identity && writers == Writers::Fenced && prior);
                                }
                                if !identity {
                                    assert_eq!(d.action, Action::RequireManualRecovery);
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
