from aiogram.fsm.state import State, StatesGroup


class OnboardingStates(StatesGroup):
    entering_business_name = State()
    selecting_working_hours_start_hour = State()
    selecting_working_hours_start_minute = State()
    selecting_working_hours_end_hour = State()
    selecting_working_hours_end_minute = State()
    selecting_weekend_days = State()
    selecting_plan = State()
    confirming_business = State()
    entering_bot_token = State()
    waiting_for_payment = State()
