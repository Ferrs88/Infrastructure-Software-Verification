---------------------- MODULE ConcurrentCounter ----------------------
EXTENDS Naturals

Proc == {1, 2}

VARIABLES x, pc

vars == <<x, pc>>

Init ==
    /\ x = 0
    /\ pc = [p \in Proc |-> "ready"]

Increment(p) ==
    /\ pc[p] = "ready"
    /\ x' = x + 1
    /\ pc' = [pc EXCEPT ![p] = "done"]

Next ==
    \E p \in Proc:
        Increment(p)

Spec ==
    Init /\ [][Next]_vars

BothDone ==
    \A p \in Proc:
        pc[p] = "done"

ExpectedTwo ==
    BothDone => x = 2

=====================================================================