------------------------ MODULE MultiParameterCounter ------------------------
EXTENDS Integers

VARIABLE x

MC_CNodes == {"c1", "c2", "c3"}
MC_FNodes == {"f1"}
MC_Quorums == {{"c1", "c2", "f1"}, {"c1", "c3", "f1"}, {"c2", "c3", "f1"}}
MCTBlocks == 4
MaxEpoch == 2
MC_Epochs == -1..MaxEpoch
MC_Heights == -1..(MCTBlocks - 1)
MC_Infinity == MCTBlocks * 2

Init == x = 0
Next ==
    /\ x < MaxEpoch * MCTBlocks
    /\ x' = x + 1

Spec == Init /\ [][Next]_<<x>>
WithinBound == x <= MaxEpoch * MCTBlocks

=============================================================================
