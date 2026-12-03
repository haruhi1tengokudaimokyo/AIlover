"""Remote adapters: credentials stay in backend environment, never in job logs."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid
import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessageChunk, AIMessage
from langchain_core.outputs import ChatGenerationChunk, ChatGeneration, ChatResult


def secret(name):
    value = os.getenv(name, '')
    if not value:
        raise ValueError('Missing backend credential: ' + name)
    return value


class TextServiceError(RuntimeError):
    """Safe, actionable messages; upstream response bodies may contain secrets."""
    MESSAGES = {
        'authentication': '文字服务的密钥或权限不可用，请在设置中检查连接配置。',
        'rate_limit': '文字服务现在比较忙，请稍等一会儿再重试。',
        'unavailable': '文字服务暂时不可用，请稍后重试。',
        'interrupted': '这次回复的连接中断了，未保存为完整对话。可以重试。',
        'length': '这次回复超过了长度限制，未保存为完整对话。请缩小问题范围后重试。',
        'rejected': '文字服务未能完成这次回复，请调整消息后重试。',
    }

    def __init__(self, code):
        self.code = code if code in self.MESSAGES else 'unavailable'
        super().__init__(self.code)

    @property
    def user_message(self):
        return self.MESSAGES[self.code]


class DashScopeCustomChat(BaseChatModel):
    model_id: str
    key_env: str = 'DASHSCOPE_API_KEY'
    endpoint: str = 'https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation'
    temperature: float = .8

    @property
    def _llm_type(self):
        return 'dashscope-custom-model'

    def _generate(self, *args, **kwargs):
        raise NotImplementedError('Use asynchronous streamed character generation')

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        combined = None
        async for chunk in self._astream(messages, stop=stop, run_manager=run_manager, **kwargs):
            combined = chunk if combined is None else combined + chunk
            if run_manager:
                await run_manager.on_llm_new_token(chunk.message.content, chunk=chunk)
        if combined is None:
            raise TextServiceError('interrupted')
        return ChatResult(generations=[ChatGeneration(message=AIMessage(
            content=combined.message.content, usage_metadata=combined.message.usage_metadata,
            response_metadata=combined.message.response_metadata))])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        roles = {'human': 'user', 'ai': 'assistant', 'system': 'system'}
        payload = {'model': self.model_id, 'input': {'messages': [
            {'role': roles[m.type], 'content': m.content} for m in messages]},
            'parameters': {'result_format': 'message', 'incremental_output': True,
                           'max_tokens': 1000, 'temperature': self.temperature}}
        if stop:
            payload['parameters']['stop'] = stop
        finished, usage = False, None
        async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), trust_env=False) as client:
            async with client.stream('POST', self.endpoint, json=payload, headers={
                'Authorization': 'Bearer ' + secret(self.key_env), 'X-DashScope-SSE': 'enable'}) as response:
                if response.status_code in (401, 403):
                    raise TextServiceError('authentication')
                if response.status_code == 429:
                    raise TextServiceError('rate_limit')
                if response.status_code >= 500:
                    raise TextServiceError('unavailable')
                if not response.is_success:
                    raise TextServiceError('rejected')
                async for line in response.aiter_lines():
                    if not line.startswith('data:'):
                        continue
                    if line[5:].strip() == '[DONE]':
                        break
                    try:
                        data = json.loads(line[5:])
                    except ValueError:
                        raise TextServiceError('interrupted') from None
                    if data.get('code'):
                        raise TextServiceError('rejected')
                    # DashScope sends cumulative usage on successive packets.
                    # Emit it exactly once so LangChain does not sum the totals.
                    if data.get('usage'):
                        usage = data['usage']
                    for choice in data.get('output', {}).get('choices', []):
                        reason = choice.get('finish_reason')
                        if reason == 'length':
                            raise TextServiceError('length')
                        if reason not in (None, '', 'null', 'stop'):
                            raise TextServiceError('rejected')
                        content = choice.get('message', {}).get('content', '')
                        if content:
                            yield ChatGenerationChunk(message=AIMessageChunk(content=content))
                        if reason == 'stop':
                            finished = True
        if not finished:
            # EOF alone does not prove completion. Do not persist a cut-off reply
            # or feed it into the character's long-term memory.
            raise TextServiceError('interrupted')
        counts = None
        if usage and all(isinstance(usage.get(k), int) and usage[k] >= 0
                         for k in ('input_tokens', 'output_tokens')):
            counts = {'input_tokens': usage['input_tokens'], 'output_tokens': usage['output_tokens'],
                      'total_tokens': usage['input_tokens'] + usage['output_tokens']}
        yield ChatGenerationChunk(message=AIMessageChunk(content='', usage_metadata=counts,
            response_metadata={'finish_reason': 'stop'}))


class RunPodVoiceProvider:
    async def stream(self, texts, emit, voice):
        from web.character_runtime import character_route
        role = voice.removeprefix('trained:')
        route = character_route(role)
        endpoint = route['runpod_endpoint_id']
        if not re.fullmatch(r'[A-Za-z0-9_-]+', endpoint):
            raise ValueError('Invalid endpoint identifier')
        headers = {'Authorization': 'Bearer ' + secret(route.get('tts_key_env', 'RUNPOD_API_KEY'))}
        signing = secret(route.get('worker_secret_env', 'RUNPOD_WORKER_SECRET'))
        url = 'https://api.runpod.ai/v2/' + endpoint
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            while True:
                sentence = await texts.get()
                if sentence is None:
                    return
                payload = {'role': role, 'text': sentence.text, 'request_id': uuid.uuid4().hex, 'timestamp': int(time.time())}
                canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
                payload['signature'] = hmac.new(signing.encode(), canonical, hashlib.sha256).hexdigest()
                job_id, complete = None, False
                try:
                    async with asyncio.timeout(float(os.getenv('RUNPOD_TTS_TIMEOUT', '240'))):
                        # Do not retry a possibly accepted POST and create duplicate paid jobs.
                        response = await client.post(url + '/run', headers=headers, json={'input': payload})
                        response.raise_for_status()
                        received_id = response.json()['id']
                        if not isinstance(received_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', received_id):
                            raise ValueError('Invalid job identifier')
                        job_id = received_id
                        while True:
                            for attempt in range(3):
                                try:
                                    result = await client.get(url + '/status/' + job_id, headers=headers)
                                    result.raise_for_status()
                                    break
                                except httpx.HTTPStatusError as exc:
                                    if attempt == 2 or (exc.response.status_code != 429 and exc.response.status_code < 500):
                                        raise
                                except httpx.TransportError:
                                    if attempt == 2:
                                        raise
                                await asyncio.sleep(.5 * (attempt + 1))
                            data = result.json()
                            if data['status'] == 'COMPLETED':
                                output = data['output']
                                if output.get('role') != role or output.get('request_id') != payload['request_id'] or output.get('mime') != 'audio/mpeg':
                                    raise ValueError('Cross-role or invalid audio response')
                                encoded = output['audio_base64']
                                if len(encoded) > 16 * 1024**2:
                                    raise ValueError('Audio response too large')
                                audio = base64.b64decode(encoded, validate=True)
                                if not (audio.startswith(b'ID3') or audio[:1] == b'\xff'):
                                    raise ValueError('Invalid MP3 payload')
                                emit({'audio': encoded})
                                complete = True
                                break
                            if data['status'] in ('FAILED', 'CANCELLED', 'TIMED_OUT'):
                                raise RuntimeError('Remote voice job failed')
                            await asyncio.sleep(.5)
                finally:
                    if job_id and not complete:
                        async def cancel_job():
                            try:
                                async with asyncio.timeout(3):
                                    await client.post(url + '/cancel/' + job_id, headers=headers)
                            except (httpx.HTTPError, TimeoutError):
                                pass
                        await asyncio.shield(cancel_job())
