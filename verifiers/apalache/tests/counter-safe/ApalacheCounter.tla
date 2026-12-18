---------------------- MODULE ApalacheCounter ----------------------
EXTENDS Integers
VARIABLE
    \* @type: Int;
    x
MaxEpoch == 2
Init == x = 0
Next ==
    /\ x < MaxEpoch
    /\ x' = x + 1
CounterInv == x \in 0..MaxEpoch
WithinBound == x <= MaxEpoch
NeverOne == x # 1
===================================================================
