"""The site plans a whole trip by itself, in the background, from what the traveler asked for and the guides they uploaded.

``routes`` starts and stops it and says how far it is; ``planner`` reads the trip, has the engine judge a plan and saves it;
``worker`` does the steps, also after a restart; ``store`` keeps how far each one is; ``asking`` is what the model is asked and
how its answer is read; ``checks`` finds what is wrong with a plan without a model; ``days`` turns an answer into days of the
trip, around what is there already; ``places`` finds out where things are. What a plan uses up is counted in ``allowance``.
"""
