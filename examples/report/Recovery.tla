--------------------------- MODULE Recovery ---------------------------
EXTENDS TwoPhase

VARIABLE restarted

LoseDecision == 0

Init == TPInit /\ restarted = FALSE

Restart ==
    /\ ~restarted
    /\ tmState \in {"committed", "aborted"}
    /\ restarted' = TRUE
    /\ tmState' = IF LoseDecision = 1 THEN "init" ELSE tmState
    /\ tmPrepared' = {}
    /\ UNCHANGED <<rmState, msgs>>

Next == (TPNext /\ UNCHANGED restarted) \/ Restart

Agreement ==
    \A p, q \in RM :
        ~(rmState[p] = "committed" /\ rmState[q] = "aborted")

Spec == Init /\ [][Next]_<<rmState, tmState, tmPrepared, msgs, restarted>>
=======================================================================
