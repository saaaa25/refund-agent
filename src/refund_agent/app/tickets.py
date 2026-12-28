from sqlalchemy import Connection, func, insert, select, update

from refund_agent.app.models import Message, Ticket
from refund_agent.app.queue import enqueue


class TicketNotFound(Exception):
    """No such ticket, or it belongs to someone else: the caller cannot tell which."""


class NotWaitingForCustomer(Exception):
    pass


def create_ticket(conn: Connection, customer_id: int, message: str) -> int:
    """The ticket, the message and the job are saved together, so none can exist alone."""
    ticket_id = conn.scalar(insert(Ticket).values(customer_id=customer_id, status="processing").returning(Ticket.id))
    conn.execute(insert(Message).values(ticket_id=ticket_id, role="customer", content=message))
    enqueue(conn, ticket_id)
    return ticket_id


def list_tickets(conn: Connection, customer_id: int | None = None) -> list:
    """The newest 50, each with the message it started with. Without a customer: everyone's."""
    message = (
        select(Message.content).where(Message.ticket_id == Ticket.id).order_by(Message.id).limit(1).scalar_subquery()
    )
    query = select(
        Ticket.id, Ticket.customer_id, Ticket.order_id, Ticket.status, Ticket.updated_at, message.label("message")
    ).where(Ticket.id > 0)  # The seeded refund history has negative ids.
    if customer_id is not None:
        query = query.where(Ticket.customer_id == customer_id)
    return conn.execute(query.order_by(Ticket.id.desc()).limit(50)).all()


def add_customer_message(conn: Connection, customer_id: int, ticket_id: int, message: str) -> None:
    status = conn.scalar(
        select(Ticket.status).where(Ticket.id == ticket_id, Ticket.customer_id == customer_id).with_for_update()
    )
    if status is None:
        raise TicketNotFound
    if status != "waiting_customer":
        raise NotWaitingForCustomer
    conn.execute(insert(Message).values(ticket_id=ticket_id, role="customer", content=message))
    set_status(conn, ticket_id, "processing")
    enqueue(conn, ticket_id)


def set_status(conn: Connection, ticket_id: int, status: str) -> None:
    conn.execute(update(Ticket).where(Ticket.id == ticket_id).values(status=status, updated_at=func.now()))

