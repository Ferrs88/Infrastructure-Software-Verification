--------------------------- MODULE EpochCounter ---------------------------
EXTENDS Naturals
VARIABLE x
MaxEpoch == 2
Init == x = 0
Next ==
    /\ x < MaxEpoch
    /\ x' = x + 1
Spec == Init /\ [][Next]_<<x>>
WithinBound == x <= MaxEpoch
============================================================================
