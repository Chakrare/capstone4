from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db.database import Base
from app.db.models import DeviceRow


def main() -> None:
	with TemporaryDirectory() as temporary_directory:
		database_path = Path(temporary_directory) / "sqlite-crud-demo.db"
		engine = create_engine(
			f"sqlite:///{database_path}",
			connect_args={"check_same_thread": False},
		)
		Base.metadata.create_all(bind=engine)

		try:
			with Session(engine) as session:
				device = DeviceRow(
					device_id="demo-router",
					name="Demo router",
					device_type="router",
					ip_address="192.168.1.50",
					status="online",
				)
				session.add(device)
				session.commit()
				print("Create: inserted demo-router into a temporary SQLite database.")

				saved_device = session.scalar(
					select(DeviceRow).where(DeviceRow.device_id == "demo-router")
				)
				print(f"Read: loaded {saved_device.device_id} ({saved_device.status}).")

				saved_device.status = "offline"
				session.commit()
				print(f"Update: changed {saved_device.device_id} to {saved_device.status}.")

				session.delete(saved_device)
				session.commit()
				deleted_device = session.scalar(
					select(DeviceRow).where(DeviceRow.device_id == "demo-router")
				)
				print(
					"Delete: removed demo-router with Session.delete(); "
					f"remaining row: {deleted_device}."
				)
		finally:
			engine.dispose()


if __name__ == "__main__":
	main()