"""Controlled travel tools for the SmartTrip Agent."""

import re
from collections.abc import Callable
from datetime import date
from threading import Lock
from typing import Any, Literal
from urllib.parse import urlencode

from strands import tool

from buyer.services.operational_repository import OperationalRepository
from buyer.services.operational_x402_client import OperationalX402HttpClient
from buyer.services.payment_validator import (
    SERVICE_PRICES,
    InsufficientBudgetError,
)
from buyer.services.task_models import TaskStatus
from buyer.services.x402_client import (
    ConsultationResult,
    PaymentPendingError,
    UnresolvedPaymentError,
)

AttractionCategory = Literal[
    "culture",
    "history",
    "museum",
    "boat-tour",
]

TransportMode = Literal[
    "walking",
    "car",
    "public-transport",
]

USDC_SCALE = 1_000_000

TravelTool = Callable[..., dict[str, Any]]


def valid_attraction_id(value: str) -> bool:
    """Validate an attraction identifier."""

    return (
        isinstance(value, str) and re.fullmatch(r"[a-z0-9-]{1,100}", value) is not None
    )


def valid_date(value: str) -> bool:
    """Validate a canonical ISO calendar date."""

    if not isinstance(value, str):
        return False

    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        return False

    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def valid_time(value: str) -> bool:
    """Validate a 24-hour time."""

    return (
        isinstance(value, str)
        and re.fullmatch(
            r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",
            value,
        )
        is not None
    )


def tool_error(
    code: str,
    message: str,
) -> dict[str, Any]:
    """Return a controlled error without exposing internals."""

    return {
        "status": "error",
        "code": code,
        "message": message,
    }


def format_usdc(units: int) -> str:
    """Format integer USDC units without floating-point arithmetic."""

    whole, fraction = divmod(units, USDC_SCALE)

    return f"{whole}.{fraction:06d}"


def consultation_response(
    result: ConsultationResult,
) -> dict[str, Any]:
    """Expose consultation data and actual spending."""

    return {
        "status": "success",
        "result": result.data,
        "consultation_cost_usdc": format_usdc(result.paid_units),
        "transaction_hash": result.transaction,
    }


def create_travel_tools(
    *,
    client: OperationalX402HttpClient,
    repository: OperationalRepository,
    seller_base_url: str,
    task_id: str,
    user_id: str,
) -> list[TravelTool]:
    """Create tools bound to an authenticated task."""

    base_url = seller_base_url.rstrip("/")
    execution_lock = Lock()
    execution_blocked = False
    offers_discovered = False

    def get_resource(
        path: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Execute a controlled consultation."""

        nonlocal execution_blocked, offers_discovered

        url = f"{base_url}{path}"

        if params:
            url = f"{url}?{urlencode(params)}"

        with execution_lock:
            if execution_blocked:
                return tool_error(
                    "EXECUTION_BLOCKED",
                    "Consultas interrompidas por seguranca. "
                    "Nao tente novamente nesta execucao.",
                )

            if path in SERVICE_PRICES and not offers_discovered:
                return tool_error(
                    "OFFERS_REQUIRED",
                    "Consulte listar_ofertas antes de solicitar informacoes pagas.",
                )

            try:
                result = client.get(url)

                if path == "/ofertas":
                    offers = result.data.get("data")

                    offers_discovered = (
                        result.paid_units == 0
                        and isinstance(offers, list)
                        and bool(offers)
                    )

                    if not offers_discovered:
                        return tool_error(
                            "INVALID_OFFERS",
                            "Nao foi possivel obter ofertas validas.",
                        )

                return consultation_response(result)

            except InsufficientBudgetError:
                return tool_error(
                    "INSUFFICIENT_BUDGET",
                    "Orcamento insuficiente para esta consulta. "
                    "Utilize os dados ja obtidos ou fontes gratuitas.",
                )

            except (
                PaymentPendingError,
                UnresolvedPaymentError,
            ):
                execution_blocked = True

                return tool_error(
                    "PAYMENT_UNRESOLVED",
                    "Pagamento ou tarefa requer verificacao. "
                    "Nao realize novas consultas nesta execucao.",
                )

            except Exception:
                execution_blocked = True

                return tool_error(
                    "CONSULTATION_FAILED",
                    "Nao foi possivel concluir a consulta. "
                    "Nao tente novamente nesta execucao.",
                )

    @tool
    def listar_atracoes(
        category: AttractionCategory | None = None,
        free_admission: bool | None = None,
    ) -> dict[str, Any]:
        """Liste gratuitamente as atracoes turisticas disponiveis.

        Args:
            category: Categoria opcional da atracao: culture, history,
                museum ou boat-tour.
            free_admission: Filtre por entrada gratuita quando informado.

        Returns:
            Atracoes turisticas simuladas e metadados da consulta.
        """

        params: dict[str, str] = {}

        if category is not None:
            if category not in (
                "culture",
                "history",
                "museum",
                "boat-tour",
            ):
                return {
                    "status": "error",
                    "code": "INVALID_CATEGORY",
                }

            params["category"] = category

        if free_admission is not None:
            if type(free_admission) is not bool:
                return {
                    "status": "error",
                    "code": "INVALID_FREE_ADMISSION",
                }

            params["freeAdmission"] = str(free_admission).lower()

        return get_resource("/atracoes", params)

    @tool
    def listar_ofertas() -> dict[str, Any]:
        """Liste gratuitamente os fornecedores de informacoes turisticas.

        Retorna precos, cobertura, frequencia de atualizacao e
        caracteristicas comerciais dos servicos disponiveis.
        Consulte estas informacoes antes de escolher um servico pago.
        """

        return get_resource("/ofertas")

    @tool
    def consultar_orcamento() -> dict[str, Any]:
        """Consulte gratuitamente o orcamento autorizado da tarefa.

        Retorna o limite, os gastos confirmados, os valores pendentes
        e o saldo disponivel em USDC.

        Esta ferramenta nao altera o orcamento e nao realiza pagamentos.
        """

        with execution_lock:
            task = repository.get(
                task_id=task_id,
                user_id=user_id,
            )

            return {
                "status": "success",
                "task_status": task.status.value,
                "budget_limit_usdc": format_usdc(task.budget_limit_units),
                "confirmed_usdc": format_usdc(task.confirmed_units),
                "pending_usdc": format_usdc(task.pending_units),
                "available_usdc": format_usdc(task.available_units),
                "payments_allowed": (
                    not execution_blocked
                    and task.status is TaskStatus.RUNNING
                    and task.pending_units == 0
                    and task.available_units >= 10_000
                ),
            }

    @tool
    def consultar_agenda(
        attraction_id: str,
        start_date: str,
        end_date: str,
    ) -> dict[str, Any]:
        """Consulte horarios e precos estimados de uma atracao.

        Custo: 0.01 USDC por consulta.
        Nao garante disponibilidade de vagas.
        Utilize quando datas flexiveis e estimativas forem suficientes.

        Args:
            attraction_id: Identificador obtido no catalogo de atracoes.
            start_date: Data inicial no formato YYYY-MM-DD.
            end_date: Data final no formato YYYY-MM-DD.
        """

        if not valid_attraction_id(attraction_id):
            return tool_error(
                "INVALID_ATTRACTION",
                "Identificador de atracao invalido.",
            )

        if not valid_date(start_date) or not valid_date(end_date):
            return tool_error(
                "INVALID_DATE",
                "Informe datas validas no formato YYYY-MM-DD.",
            )

        if start_date > end_date:
            return tool_error(
                "INVALID_DATE_RANGE",
                "A data inicial deve ser anterior ou igual a final.",
            )

        return get_resource(
            "/agenda/cotacoes",
            {
                "attractionId": attraction_id,
                "startDate": start_date,
                "endDate": end_date,
            },
        )

    @tool
    def consultar_bilheteria(
        attraction_id: str,
        date: str,
        group_size: int,
    ) -> dict[str, Any]:
        """Consulte precos finais e disponibilidade de vagas.

        Custo: 0.03 USDC por consulta.
        Utilize quando o viajante precisar confirmar horarios,
        precos finais e vagas suficientes para seu grupo.
        Esta consulta nao compra ingressos nem cria reservas.

        Args:
            attraction_id: Identificador obtido no catalogo de atracoes.
            date: Data desejada no formato YYYY-MM-DD.
            group_size: Quantidade de viajantes, entre 1 e 100.
        """

        if not valid_attraction_id(attraction_id):
            return tool_error(
                "INVALID_ATTRACTION",
                "Identificador de atracao invalido.",
            )

        if not valid_date(date):
            return tool_error(
                "INVALID_DATE",
                "Informe uma data valida no formato YYYY-MM-DD.",
            )

        if type(group_size) is not int or not 1 <= group_size <= 100:
            return tool_error(
                "INVALID_GROUP_SIZE",
                "O grupo deve possuir entre 1 e 100 pessoas.",
            )

        return get_resource(
            "/bilheteria/cotacoes",
            {
                "attractionId": attraction_id,
                "date": date,
                "groupSize": str(group_size),
            },
        )

    @tool
    def consultar_mobilidade(
        origin_id: str,
        destination_id: str,
        departure_time: str,
        transport_mode: TransportMode,
    ) -> dict[str, Any]:
        """Consulte o tempo estimado de deslocamento entre atracoes.

        Custo: 0.02 USDC por consulta.
        Utilize quando o deslocamento puder afetar a viabilidade
        do roteiro ou a chegada a uma sessao.
        A estimativa nao representa garantia de chegada.

        Args:
            origin_id: Identificador da atracao de origem.
            destination_id: Identificador da atracao de destino.
            departure_time: Horario de partida no formato HH:MM.
            transport_mode: walking, car ou public-transport.
        """

        if not valid_attraction_id(origin_id) or not valid_attraction_id(
            destination_id
        ):
            return tool_error(
                "INVALID_ATTRACTION",
                "Identificador de origem ou destino invalido.",
            )

        if origin_id == destination_id:
            return tool_error(
                "INVALID_ROUTE",
                "Origem e destino devem ser diferentes.",
            )

        if not valid_time(departure_time):
            return tool_error(
                "INVALID_TIME",
                "Informe um horario valido no formato HH:MM.",
            )

        if transport_mode not in (
            "walking",
            "car",
            "public-transport",
        ):
            return tool_error(
                "INVALID_TRANSPORT_MODE",
                "Modalidade de transporte invalida.",
            )

        return get_resource(
            "/mobilidade/tempo-de-trajeto",
            {
                "originId": origin_id,
                "destinationId": destination_id,
                "departureTime": departure_time,
                "transportMode": transport_mode,
            },
        )

    @tool
    def calcular_viabilidade_horario(
        departure_time: str,
        duration_minutes: int,
        activity_start_time: str,
    ) -> dict[str, Any]:
        """Calcule deterministicamente a viabilidade de uma atividade.

        Ferramenta gratuita, sem consultas externas ou pagamentos.
        Considere a partida e o inicio da atividade no mesmo dia.

        Utilize esta ferramenta para verificar cada horario candidato
        quando houver uma estimativa de deslocamento.

        Uma margem negativa representa atraso, nao antecedencia.
        Nunca recomende uma atividade com feasible igual a false.

        Args:
            departure_time: Horario de partida no formato HH:MM.
            duration_minutes: Duracao estimada do deslocamento em minutos.
            activity_start_time: Inicio da atividade no formato HH:MM.

        Returns:
            Horario estimado de chegada, margem temporal e viabilidade.
        """

        if not valid_time(departure_time) or not valid_time(activity_start_time):
            return tool_error(
                "INVALID_TIME",
                "Informe horarios validos no formato HH:MM.",
            )

        if type(duration_minutes) is not int or duration_minutes < 0:
            return tool_error(
                "INVALID_DURATION",
                "A duracao deve ser um inteiro nao negativo.",
            )

        departure_hour, departure_minute = map(int, departure_time.split(":"))

        activity_hour, activity_minute = map(int, activity_start_time.split(":"))

        departure_total = departure_hour * 60 + departure_minute

        activity_total = activity_hour * 60 + activity_minute

        arrival_total = departure_total + duration_minutes

        arrival_day_offset, arrival_minutes = divmod(arrival_total, 1440)

        arrival_hour, arrival_minute = divmod(arrival_minutes, 60)

        estimated_arrival_time = f"{arrival_hour:02d}:{arrival_minute:02d}"

        margin_minutes = activity_total - arrival_total

        return {
            "status": "success",
            "departure_time": departure_time,
            "estimated_arrival_time": estimated_arrival_time,
            "arrival_day_offset": arrival_day_offset,
            "activity_start_time": activity_start_time,
            "margin_minutes": margin_minutes,
            "feasible": margin_minutes >= 0,
        }

    return [
        listar_atracoes,
        listar_ofertas,
        consultar_orcamento,
        consultar_agenda,
        consultar_bilheteria,
        consultar_mobilidade,
        calcular_viabilidade_horario,
    ]
