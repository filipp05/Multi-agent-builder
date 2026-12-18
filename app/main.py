"""Shared closed staging app. One worker; secrets only in process environment."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from app.brief.api import create_app as brief_app
from app.brief.model import CodexModel
from app.brief.presentation import present
from app.brief.types import CommandMeta
from app.providers.bedrock import BedrockModel
from app.providers.openai_api import OpenAIModel
from app.providers.gemini import GeminiImageModel
from app.studio.service import Studio
from app.studio.api import router as studio_router
from app.studio.connector import router as mcp_router
from app.pipeline import Pipeline
from app.execution import ExecutionStore, router as execution_router
from app.project_evidence import router as evidence_router
from app.procurement import api as oleg
from app.planning.api import configure as configure_karina
from app.planning.conclusion import plan_conclusion

BASE=Path(__file__).parent
class PlanCommand(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action_id:str=Field(min_length=1,max_length=100)
    expected_version:int=Field(ge=0)
    concept_id:str|None=Field(default=None,max_length=100)
    expected_run:str|None=Field(default=None,max_length=100)
    resume_resolution: bool = False
    use_preview: bool = False


class BasketCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action_id: str = Field(min_length=1, max_length=100)
    expected_run: str = Field(min_length=1, max_length=100)
    choices: dict[str, str]


class TradeoffCommand(CommandMeta):
    run_id: str = Field(min_length=1, max_length=100)
    option_id: str = Field(min_length=1, max_length=100)


def create_app(*, data_dir=None,model=None,allowed_hosts=None,images=None):
    data=Path(data_dir or os.environ.get('RENOVATION_DATA_DIR','.scratch/deployment'))
    if model is None:
        provider=os.environ.get('MODEL_PROVIDER','bedrock')
        if provider=='codex':model=CodexModel(model=os.environ.get('CODEX_MODEL_ID','gpt-6-astra'))
        elif provider=='openai':model=OpenAIModel.from_env(data)
        elif provider=='bedrock':
            model=BedrockModel(region=os.environ.get('AWS_REGION','us-east-2'),
                model=os.environ.get('BEDROCK_MODEL_ID','amazon.nova-lite-v1:0'),ledger=data/'usage.sqlite3',
                budget_usd=os.environ.get('MODEL_BUDGET_USD','5'),
                input_rate=os.environ.get('MODEL_INPUT_USD_PER_MILLION'),
                output_rate=os.environ.get('MODEL_OUTPUT_USD_PER_MILLION'))
        else:raise ValueError('Unknown model provider')
    hosts=allowed_hosts or os.environ.get('ALLOWED_HOSTS','localhost,127.0.0.1,testserver').split(',')
    app=brief_app(db_path=data/'brief.sqlite3',model=model,allowed_hosts=hosts)
    original=app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            app.state.pipeline=Pipeline(app.state.repo,model,data/'plans.sqlite3')
            app.state.execution = ExecutionStore(app.state.pipeline.store.path)
            app.state.studio=Studio(app.state,data,model,images or GeminiImageModel.from_env(data))
            try:yield
            finally:
                await app.state.studio.close()
                await app.state.pipeline.close()
    app.router.lifespan_context=lifespan
    app.state.oleg_model=model
    app.mount('/oleg/static',StaticFiles(directory=oleg.BASE/'static'),name='oleg-static')
    app.include_router(studio_router)
    app.include_router(mcp_router)
    app.include_router(oleg.router)
    app.include_router(execution_router)
    app.include_router(evidence_router)
    configure_karina(app,model)
    app.mount('/mvp/static',StaticFiles(directory=BASE/'static'),name='mvp-static')
    @app.get('/plan')
    async def page():return FileResponse(BASE/'static/plan.html')
    @app.get('/health')
    async def health():return {'status':'ok','provider':os.environ.get('MODEL_PROVIDER','bedrock'),'model':getattr(model,'model',None),'check':'process_only'}
    @app.get('/api/projects/{pid}/plan')
    async def get_plan(pid:str):
        app.state.repo.get_project(pid)
        plan = app.state.pipeline.current(pid)
        if plan:
            plan['audit_conclusion'] = plan_conclusion(
                plan['bundle'], semantic_checked=plan.get('controller') is not None)
        return plan
    @app.get('/api/projects/{pid}/plan/history')
    async def history(pid:str):
        app.state.repo.get_project(pid)
        return app.state.pipeline.store.history(pid)
    @app.post('/api/projects/{pid}/plan',status_code=202)
    async def start(pid:str,body:PlanCommand):
        return await app.state.pipeline.start(pid,body.action_id,body.expected_version,body.concept_id,
                                              body.expected_run,resume_resolution=body.resume_resolution,
                                              use_preview=body.use_preview)
    @app.post('/api/projects/{pid}/plan/resolve')
    async def resolve(pid: str, body: TradeoffCommand):
        state = await app.state.pipeline.stage_tradeoff(
            app.state.service, pid, body, body.run_id, body.option_id)
        return present(state)
    @app.post('/api/projects/{pid}/plan/basket', status_code=202)
    async def revise_basket(pid: str, body: BasketCommand):
        return await app.state.pipeline.revise_basket(
            pid, body.action_id, body.expected_run, body.choices,
            execution=getattr(app.state, 'execution', None))

    @app.post('/api/projects/{pid}/plan/cancel')
    async def cancel(pid:str):return await app.state.pipeline.cancel(pid)
    return app

app=create_app()
