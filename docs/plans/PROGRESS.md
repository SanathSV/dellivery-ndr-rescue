12/22/2026
- Done: Have ideated well and figured out whats to be done and how its working
- Next: we will implement the phase wise plan
- Blocked on: should properly understand and work on the scheduling part of this 
- learnt :  NDR(what we get from TMS within PG), AWB(the order id of the item/shipment id), ndr_id(id of the ndr), TMS key(this is the api key that connects to the right TMS server), idempotency key(we make this within db for countering 500s), eval hook(judges will use this endpoints for coms between our model and their tms), desk item(we push convos there if needed).


12/23/2026
- Done : moved the working verticle of CHANGE of dates on to CLOUD !
- Next
- Blocked on :"If a customer changes their mind after we've booked, can we rebook once? Does a second booking replace the first on the run, and what time is the run locked?"
        - If he says it replaces and the lock is 6 am, the rule becomes: the bot may rebook once, before 6 am on the booked day. Otherwise it goes to the desk.
        - If he says it adds a stop, the answer is always the desk.

- learnt : made AWB DLVS3BFCB22D for testing the system




12/24/2026
-> learnt that the monthly spending to run this is roughly around 2k INR which isnt bad cause its helping reduce the burn cause of the COD failure !
-> EC2 + elastic ip +disk space is $22 roughly cause of the heavy polling cause TMS webhook is bad !!!
-> and sarvam the ai api is roughly 50rs worst case soo tahts peace
-> maybe adding extra costs for specific URLs etc...