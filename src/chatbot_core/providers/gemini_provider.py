"""
Google Gemini chat provider.

Uses the google-genai SDK as demonstrated in the reference project (anime-pv-ocr).
Supports streaming responses and custom base URLs for proxy endpoints.
"""

from pathlib import Path
from typing import Optional, Generator, Callable, Dict, Any

from .base import ChatProvider, ChatResponse
from ..data_types import ChatThread, MediaAttachment
from ..model_resolver import ResolvedModelConfig
from ..thinking_resolver import resolve_thinking


class GeminiProvider(ChatProvider):
    """
    Provider for Google Gemini API.
    
    Based on the implementation in ../anime-pv-ocr/src/gemini_client.py.
    Uses google.genai SDK with streaming support.
    """
    
    def __init__(self, config: ResolvedModelConfig):
        super().__init__(config)
        self._client = None

    AUDIO_MIME_TYPES = frozenset({
        "audio/mpeg", "audio/mp4", "audio/aac", "audio/wav", "audio/ogg",
    })

    @staticmethod
    def _usage(metadata) -> dict:
        if not metadata:
            return {}
        prompt = getattr(metadata, "prompt_token_count", 0) or 0
        completion = getattr(metadata, "candidates_token_count", 0) or 0
        thoughts = getattr(metadata, "thoughts_token_count", 0) or 0
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "thought_tokens": thoughts,
            "cached_tokens": getattr(metadata, "cached_content_token_count", 0) or 0,
            "total_tokens": getattr(metadata, "total_token_count", 0) or prompt + completion + thoughts,
        }
    
    def _get_client(self):
        """Lazy initialize the Gemini client."""
        if self._client is None:
            try:
                import google.genai as genai
            except ImportError:
                raise ImportError(
                    "google-genai package is required for Gemini provider. "
                    "Install with: pip install google-genai"
                )
            
            client_kwargs = {
                "api_key": self.config.token,
            }
            
            # Custom base URL for proxy endpoints
            if self.config.endpoint:
                base_url = self.config.endpoint.rstrip('/')
                client_kwargs["http_options"] = {"base_url": base_url}
                print(f"[GeminiProvider] Using custom base URL: {base_url}")
            else:
                print("[GeminiProvider] Using default Google Gemini API endpoint")
            
            self._client = genai.Client(**client_kwargs)
        
        return self._client
    
    def chat(self, thread: ChatThread,
             temperature: Optional[float] = None,
             max_tokens: Optional[int] = None,
             request_options: Optional[Dict[str, Any]] = None) -> ChatResponse:
        """
        Send a chat request and return the complete response.
        """
        client = self._get_client()
        
        # Convert thread to Gemini format
        system_instruction, contents = thread.to_gemini_contents()
        
        # Build config
        config = self._build_config(temperature, max_tokens, system_instruction, request_options=request_options)
        
        try:
            response = client.models.generate_content(
                model=self.config.api_name,
                contents=self._format_contents(contents),
                config=config,
            )
            
            # Extract content
            content = ""
            thought_text = ""
            if response.candidates:
                for cand in response.candidates[:1]:
                    if cand.content and cand.content.parts:
                        for part in cand.content.parts:
                            if hasattr(part, 'text') and part.text:
                                if getattr(part, "thought", False):
                                    thought_text += part.text
                                else:
                                    content += part.text
            
            # Usage
            usage = self._usage(response.usage_metadata)
            
            finish_reason = None
            if response.candidates and response.candidates[0].finish_reason:
                finish_reason = str(response.candidates[0].finish_reason)
            
            return ChatResponse(
                content=content,
                model=self.config.model_key,
                provider=self.config.provider,
                finish_reason=finish_reason,
                usage=usage,
                raw_response=response,
                thought_text=thought_text,
            )
            
        except Exception as e:
            print(f"[GeminiProvider] Error: {e}")
            raise
    
    def chat_stream(self, thread: ChatThread,
                    temperature: Optional[float] = None,
                    max_tokens: Optional[int] = None,
                    request_options: Optional[Dict[str, Any]] = None,
                    on_token: Optional[Callable[[str], None]] = None) -> Generator[str, None, ChatResponse]:
        """
        Send a chat request and stream the response.
        """
        client = self._get_client()
        
        # Convert thread to Gemini format
        system_instruction, contents = thread.to_gemini_contents()
        
        # Build config
        config = self._build_config(temperature, max_tokens, system_instruction, request_options=request_options)
        
        full_content = ""
        thought_text = ""
        on_thought = (request_options or {}).get("on_thought")
        usage = {}
        finish_reason = None
        stream = None
        
        try:
            stream = client.models.generate_content_stream(
                model=self.config.api_name,
                contents=self._format_contents(contents),
                config=config,
            )
            for chunk in stream:
                # Update usage metadata
                if chunk.usage_metadata:
                    usage = self._usage(chunk.usage_metadata)
                
                # Extract text from chunk
                if chunk.candidates:
                    for cand in chunk.candidates[:1]:
                        if cand.content and cand.content.parts:
                            for part in cand.content.parts:
                                if hasattr(part, 'text') and part.text:
                                    if getattr(part, "thought", False):
                                        thought_text += part.text
                                        if on_thought:
                                            on_thought(part.text)
                                        continue
                                    full_content += part.text
                                    if on_token:
                                        on_token(part.text)
                                    yield part.text
                        
                        if cand.finish_reason:
                            finish_reason = str(cand.finish_reason)
            
            return ChatResponse(
                content=full_content,
                model=self.config.model_key,
                provider=self.config.provider,
                finish_reason=finish_reason,
                usage=usage,
                raw_response=None,
                thought_text=thought_text,
            )
            
        except Exception as e:
            print(f"[GeminiProvider] Stream error: {e}")
            raise
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()
    
    def _build_config(
        self,
        temperature: Optional[float],
        max_tokens: Optional[int],
        system_instruction: Optional[str],
        *,
        request_options: Optional[Dict[str, Any]] = None,
    ) -> dict:
        """Build generation config for Gemini API."""
        try:
            import google.genai.types as types
        except ImportError:
            types = None
        
        config = {}
        
        # Temperature
        temp = self._resolve_temperature(temperature)
        if temp is not None:
            config["temperature"] = temp
        
        # Top P
        if self.config.default_top_p is not None:
            config["top_p"] = self.config.default_top_p
        
        # Max tokens
        max_tok = self._resolve_max_tokens(max_tokens)
        if max_tok:
            config["max_output_tokens"] = max_tok
        
        # System instruction
        if system_instruction:
            config["system_instruction"] = system_instruction

        # Thinking config (Gemini 2.5 budget / Gemini 3 level)
        try:
            thinking_level = (request_options or {}).get("thinking_level")
            task_key = (request_options or {}).get("task_key")
            resolved = resolve_thinking(self.config, thinking_level, task_key=task_key)
            if resolved.gemini_thinking_config:
                if types is not None:
                    try:
                        # google.genai.types.ThinkingConfig uses snake_case fields
                        config["thinking_config"] = types.ThinkingConfig(**resolved.gemini_thinking_config)
                    except Exception:
                        config["thinking_config"] = resolved.gemini_thinking_config
                else:
                    config["thinking_config"] = resolved.gemini_thinking_config
        except Exception as e:
            print(f"[GeminiProvider] Warning: thinking resolver failed: {e}")

        if (request_options or {}).get("include_thoughts"):
            thinking = config.get("thinking_config")
            if hasattr(thinking, "model_dump"):
                thinking = thinking.model_dump(exclude_none=True)
            config["thinking_config"] = {**(thinking or {}), "include_thoughts": True}
        if timeout := (request_options or {}).get("timeout_ms"):
            config["http_options"] = {"timeout": timeout}
        
        return config if config else None
    
    def _format_contents(self, contents: list) -> list:
        """
        Format contents for Gemini API.
        
        Converts our internal format to what Gemini expects.
        """
        formatted = []
        
        for c in contents:
            role = c.get('role', 'user')
            parts = c.get('parts', [])
            
            # Keep audio and text in the same user message, in input order.
            media_parts = []
            for part in parts:
                if isinstance(part, dict) and 'text' in part:
                    if part['text']:
                        media_parts.append({"text": part['text']})
                elif isinstance(part, str):
                    if part:
                        media_parts.append({"text": part})
                elif isinstance(part, MediaAttachment):
                    if part.mime_type not in self.AUDIO_MIME_TYPES:
                        raise ValueError(f"Unsupported Gemini audio MIME: {part.mime_type}")
                    from google.genai.types import Part
                    media_parts.append(Part.from_bytes(
                        data=Path(part.path).read_bytes(), mime_type=part.mime_type
                    ))
            
            if media_parts:
                formatted.append({
                    "role": role,
                    "parts": media_parts,
                })
        
        return formatted
