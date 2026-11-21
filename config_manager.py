import yaml
from pathlib import Path
from langchain_openai import AzureChatOpenAI, ChatOpenAI

class ConfigManager:
    def __init__(self, __config_path='config.yaml'):
        self.__config_path = Path(__config_path)
        self.__config = self.__load_config()

    def __load_config(self):
        assert self.__config_path.exists(), "Config file not exists"

        with open(self.__config_path, 'r', encoding='utf-8') as file:
            return yaml.safe_load(file) or {}
    
    def __save_config(self, __config=None):
        """保存配置文件"""
        if __config is None:
            __config = self.__config
        
        with open(self.__config_path, 'w', encoding='utf-8') as file:
            yaml.dump(__config, file, allow_unicode=True, default_flow_style=False)
    
    def get(self, key, default=None):
        """获取配置值"""
        keys = key.split('.')
        value = self.__config if isinstance(self.__config, dict) else {}
        for k in keys:
            if isinstance(value, dict) and k in value:
                value = value[k]
            else:
                return default
        return value
    
    def set(self, key, value):
        """设置配置值"""
        keys = key.split('.')
        __config = self.__config
        
        # 遍历创建嵌套字典
        for k in keys[:-1]:
            if k not in __config:
                __config[k] = {}
            __config = __config[k]
        
        __config[keys[-1]] = value
        self.__save_config()
    
    def create_model(self):
        provider = self.get("inference_model.model_provider", "deepseek")
        if provider == "deepseek":
            return ChatOpenAI(
                model=self.get(f"inference_model.{provider}.model_type", ""),
                api_key=self.get(f"inference_model.{provider}.api_key", ""),
                base_url=self.get(f"inference_model.{provider}.base_url", "https://api.deepseek.com"),
                temperature=self.get(f"inference_model.{provider}.model_temperature", 0.1),
            )
        elif provider == "azure":
            return AzureChatOpenAI(
                model=self.get(f"inference_model.{provider}.model_type", ""),
                api_version=self.get(f"inference_model.{provider}.api_version", ""),
                api_key=self.get(f"inference_model.{provider}.api_key", ""),
                azure_endpoint=self.get(f"inference_model.{provider}.url", ""),
                azure_deployment=self.get(f"inference_model.{provider}.azure_deployment_name", ""),
                temperature=self.get(f"inference_model.{provider}.model_temperature", 0.4),
            )
        elif provider == "openai":
            return ChatOpenAI(
                model=self.get(f"inference_model.{provider}.model_type", ""),
                api_key=self.get(f"inference_model.{provider}.api_key", ""),
                base_url=self.get(f"inference_model.{provider}.base_url", ""),
                temperature=self.get(f"inference_model.{provider}.model_temperature", 0.4),
            )
        raise ValueError(f"Unsupported inference model provider: {provider}")

CM = ConfigManager()
