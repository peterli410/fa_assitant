import yaml
from pathlib import Path
from camel.models import ModelFactory
from camel.types import ModelPlatformType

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
    
    # def create_model(self):
    #     return ModelFactory.create(
    #         model_platform=ModelPlatformType.AZURE,
    #         model_type=self.get("azure.model_type", ""),
    #         api_version=self.get("azure.api_version", ""),
    #         api_key=self.get("azure.api_key", ""),
    #         url=self.get("azure.url", ""),
    #         azure_deployment_name=self.get("azure.azure_deployment_name", ""),
    #         model_config_dict={"temperature": self.get("azure.model_temperature", 0.4)}
    #     )
    
    def create_model(self):
        return ModelFactory.create(
            model_platform=ModelPlatformType.DEEPSEEK,
            model_type=self.get("deepseek.model_type", ""),
            api_key=self.get("deepseek.api_key", ""),
            model_config_dict={"temperature": self.get("deepseek.model_temperature", 0.1)}
        )

CM = ConfigManager()
