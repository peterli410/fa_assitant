from websockets.sync.server import serve
from websockets.sync.client import connect
import threading
import time
import pickle

class CommunicateServer:
    def __init__(self, host='localhost', port=8765):
        self.host = host
        self.port = port

    def start(self, msg_handler):
        self.__server_thread = threading.Thread(target=self.__server_task, args=(msg_handler,))
        self.__server_thread.start()

    def __server_task(self, msg_handler):
        with serve(msg_handler, self.host, self.port) as server:
            print(f"WebSocket server started at ws://{self.host}:{self.port}")
            server.serve_forever()

    def __handler(self, websocket):
        print("Client connected")
        try:
            for message in websocket:
                print(f"Received message: {message}")
                response = f"Echo: {message}"
                websocket.send(response)
        except Exception as e:
            print(f"Connection closed: {e}")

class CommunicateClient:
    def __init__(self, recv_cb, uri='ws://localhost:8765'):
        try:
            time.sleep(3)
            self.__websocket = connect(uri)
        except Exception as e:
            #print(f"Failed to connect: {e}")
            #wait 3 seconds and try again
            time.sleep(3)
            self.__websocket = connect(uri)
        self.__recv_cb = recv_cb
        self.__is_exit = False
        threading.Thread(target=self.__receive).start()

    def __receive(self):
        while not self.__is_exit:
            try:
                for message in self.__websocket:
                    self.__recv_cb(message)
            except Exception as e:
                #print(f"Connection closed: {e}")
                pass

    def send(self, message):
        try:
            self.__websocket.send(message)
        except Exception as e:
            #print(f"Failed to send message: {e}")
            pass