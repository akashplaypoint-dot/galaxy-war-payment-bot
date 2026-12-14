from aiogram.fsm.state import State, StatesGroup


class OrderFlow(StatesGroup):
    order_id = State()


class WithdrawFlow(StatesGroup):
    amount = State()
    method = State()
    network = State()
    saved_choice = State()
    details = State()


class ResellerFlow(StatesGroup):
    phone = State()
    password = State()


class PaymentProfileFlow(StatesGroup):
    method = State()
    network = State()
    details = State()


class AdminFlow(StatesGroup):
    rejection_reason = State()
    payment_proof = State()
    reseller_add = State()
    reseller_password = State()
    reseller_rate = State()
    global_rate = State()


class BroadcastFlow(StatesGroup):
    message = State()
