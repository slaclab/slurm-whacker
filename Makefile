# Makefile for Slurm Whacker
# Creates and manages a Python virtual environment for the project

VENV_DIR = venv
PYTHON = python3.9
VENV_PYTHON = $(VENV_DIR)/bin/python
VENV_PIP = $(VENV_DIR)/bin/pip
SCRIPT = kill_preemptable_jobs.py

.PHONY: all venv install clean run dry-run help dry-run-full-account run-full-account

# Default target
all: dev

# Create virtual environment
$(VENV_DIR)/bin/activate:
	@echo "Creating virtual environment..."
	$(PYTHON) -m venv $(VENV_DIR)
	@echo "Virtual environment created at $(VENV_DIR)/"

# Set up venv and install dependencies
venv: $(VENV_DIR)/bin/activate
	@echo "Installing dependencies..."
	$(VENV_PIP) install --upgrade pip
	$(VENV_PIP) install -r requirements.txt
	@echo ""
	@echo "Virtual environment ready!"
	@echo "To activate: source $(VENV_DIR)/bin/activate"
	@echo "To run script: make run"

# Install/update dependencies
install: $(VENV_DIR)/bin/activate
	@echo "Installing/updating dependencies..."
	$(VENV_PIP) install --upgrade pip
	$(VENV_PIP) install -r requirements.txt

dev: install

# Run the script in dry-run mode (default: facility matching)
dry-run: install
	@echo "Running in dry-run mode (facility matching - default)..."
	$(VENV_PYTHON) $(SCRIPT) --dry-run

# Run the script in verbose dry-run mode (default: facility matching)
dry-run-verbose: install
	@echo "Running in verbose dry-run mode (facility matching - default)..."
	$(VENV_PYTHON) $(SCRIPT) --dry-run --verbose

# Run the script (actually kill jobs - default: facility matching)
run: install
	@echo "Running script with facility matching (will kill jobs)..."
	$(VENV_PYTHON) $(SCRIPT)

# Run with verbose logging (default: facility matching)
run-verbose: install
	@echo "Running script with facility matching and verbose logging..."
	$(VENV_PYTHON) $(SCRIPT) --verbose

# Clean up virtual environment
clean:
	@echo "Removing virtual environment..."
	rm -rf $(VENV_DIR)
	@echo "Cleaning Python cache files..."
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true
	@echo "Clean complete!"

# Show help
help:
	@echo "Slurm Whacker Makefile"
	@echo ""
	@echo "Available targets:"
	@echo "  make venv                    - Create virtual environment and install dependencies (default)"
	@echo "  make install                 - Install/update dependencies in existing venv"
	@echo ""
	@echo "Dry-run (safe testing):"
	@echo "  make dry-run                      - Run in dry-run mode (facility matching - default)"
	@echo "  make dry-run-verbose              - Run in dry-run mode with verbose logging (facility)"
	@echo ""
	@echo "Execute (will kill jobs):"
	@echo "  make run                          - Run script and kill jobs (facility matching - default)"
	@echo "  make run-verbose                  - Run with verbose logging (facility matching)"
	@echo ""
	@echo "Maintenance:"
	@echo "  make clean                   - Remove virtual environment and cache files"
	@echo "  make help                    - Show this help message"
	@echo ""
	@echo "Manual usage:"
	@echo "  source venv/bin/activate"
	@echo "  python $(SCRIPT) --help"
