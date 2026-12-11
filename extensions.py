from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from flask_migrate import Migrate
db = SQLAlchemy(); login = LoginManager(); csrf = CSRFProtect(); migrate = Migrate()
